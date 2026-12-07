"""Record-level and column-level comparison of two datasets (source vs target, expected vs actual)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal


def _norm(v, tolerance: float | None):
    if v is None:
        return None
    if isinstance(v, (float, Decimal)):
        return round(float(v), 2) if tolerance is not None else float(v)
    return v


@dataclass
class RecordDiff:
    key: list[str]
    compared_columns: list[str]
    left_rows: int
    right_rows: int
    matched: int = 0
    missing_in_right: list = field(default_factory=list)
    extra_in_right: list = field(default_factory=list)
    duplicate_keys_left: list = field(default_factory=list)
    duplicate_keys_right: list = field(default_factory=list)
    mismatches: dict = field(default_factory=dict)  # column -> list of (key, left, right)

    @property
    def ok(self) -> bool:
        return not (self.missing_in_right or self.extra_in_right or self.mismatches or self.duplicate_keys_left
                    or self.duplicate_keys_right)

    def summary(self) -> dict:
        return {"key": self.key, "left_rows": self.left_rows, "right_rows": self.right_rows, "matched": self.matched,
                "missing_in_right": len(self.missing_in_right), "extra_in_right": len(self.extra_in_right),
                "duplicate_keys_left": len(self.duplicate_keys_left),
                "duplicate_keys_right": len(self.duplicate_keys_right),
                "mismatched_columns": {c: len(v) for c, v in self.mismatches.items()},
                "examples": {c: v[:3] for c, v in self.mismatches.items()}, "ok": self.ok}


def compare_records(left: list[dict], right: list[dict], key: list[str], columns: list[str] | None = None,
                    tolerance: float | None = 0.005) -> RecordDiff:
    """Compare two row sets keyed by ``key``. Numeric values compare within ``tolerance``."""
    columns = columns or [c for c in (left[0] if left else {}) if c not in key]
    diff = RecordDiff(key, columns, len(left), len(right))

    def index(rows_, dups):
        idx = {}
        for r in rows_:
            k = tuple(r[c] for c in key)
            if k in idx:
                dups.append(k)
            idx[k] = r
        return idx

    li, ri = index(left, diff.duplicate_keys_left), index(right, diff.duplicate_keys_right)
    diff.missing_in_right = sorted(set(li) - set(ri), key=str)
    diff.extra_in_right = sorted(set(ri) - set(li), key=str)
    for k in set(li) & set(ri):
        lrow, rrow = li[k], ri[k]
        same = True
        for c in columns:
            a, b = _norm(lrow.get(c), tolerance), _norm(rrow.get(c), tolerance)
            equal = (abs(a - b) <= tolerance if isinstance(a, float) and isinstance(b, float) and tolerance is not None
                     else a == b)
            if not equal:
                diff.mismatches.setdefault(c, []).append((k, lrow.get(c), rrow.get(c)))
                same = False
        diff.matched += int(same)
    return diff


def profile(rows_: list[dict], columns: list[str]) -> dict:
    out = {}
    for c in columns:
        vals = [r.get(c) for r in rows_]
        present = [v for v in vals if v is not None and v != ""]
        nums = [float(v) for v in present if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)]
        out[c] = {
            "count": len(vals), "nulls": len(vals) - len(present), "distinct": len(set(map(str, present))),
            "min": str(min(present, key=str)) if present else None, "max": str(max(present, key=str)) if present else None,
            "sum": round(sum(nums), 2) if nums and len(nums) == len(present) else None,
            "fingerprint": hashlib.sha256("\n".join(sorted(map(str, present))).encode()).hexdigest()[:16],
        }
    return out


def compare_columns(left: list[dict], right: list[dict], columns: list[str],
                    checks=("count", "nulls", "distinct", "min", "max", "sum", "fingerprint")) -> dict:
    """Column-level comparison: profiles both sides and reports every measure that differs."""
    lp, rp = profile(left, columns), profile(right, columns)
    diffs = {c: {m: (lp[c][m], rp[c][m]) for m in checks if lp[c][m] != rp[c][m]} for c in columns}
    return {"left": lp, "right": rp, "differences": {c: d for c, d in diffs.items() if d},
            "ok": not any(diffs.values())}
