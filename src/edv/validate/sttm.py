"""Source-to-target mapping validation.

Reads config/sttm.yaml and re-derives every Silver value from Bronze with the rules below. These rule
implementations are deliberately written separately from ``edv.pipeline.standardize`` (and do not import it), so a
bug in the pipeline's code is not repeated by the check.
"""

from __future__ import annotations

import re
from datetime import datetime

from edv.pipeline.warehouse import load_config, rows
from edv.validate.compare import compare_records

USPS = {"STREET": "ST", "AVENUE": "AVE", "ROAD": "RD", "BOULEVARD": "BLVD", "LANE": "LN", "DRIVE": "DR"}


def _blank(v):
    return v is None or str(v).strip() == ""


RULES = {
    "trim_collapse_titlecase": lambda v: None if _blank(v) else " ".join(v.split()).title(),
    "after_comma_titlecase": lambda v: None if _blank(v) or "," not in v else " ".join(v.split(",", 1)[1].split()).title(),
    "before_comma_titlecase": lambda v: None if _blank(v) or "," not in v else " ".join(v.split(",", 1)[0].split()).title(),
    "lower_valid_email": lambda v: (None if _blank(v) else (
        v.strip().lower() if re.fullmatch(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}", v.strip().lower()) else None)),
    "upper": lambda v: None if _blank(v) else " ".join(v.split()).upper(),
    "last4_digits": lambda v: (lambda d: d[-4:] if len(d) >= 4 else None)("".join(ch for ch in (v or "") if ch.isdigit())),
    "null": lambda v: None,
}


def _e164(v):
    digits = "".join(ch for ch in (v or "") if ch.isdigit())
    if len(digits) == 11 and digits[0] == "1":
        digits = digits[1:]
    return "+1" + digits if len(digits) == 10 else None


def _zip(v):
    digits = "".join(ch for ch in (v or "") if ch.isdigit())[:5]
    return digits.rjust(5, "0") if digits else None


def _street(v):
    if _blank(v):
        return None
    words = v.replace(".", "").replace(",", "").upper().split()
    if words[-1] in USPS:
        words[-1] = USPS[words[-1]]
    return " ".join(words)


def _ts(v):
    if _blank(v):
        return None
    v = v.strip().replace("T", " ").replace("Z", "")
    return datetime.fromisoformat(v) if len(v) > 10 else datetime.fromisoformat(v + " 00:00:00")


def _date(fmt):
    def f(v):
        if _blank(v):
            return None
        try:
            return datetime.strptime(v.strip(), fmt).date()
        except ValueError:
            return None
    return f


RULES.update({"e164_us": _e164, "zip5_lpad": _zip, "usps_street": _street, "timestamp": _ts})


def rule(name: str):
    if name.startswith("date:"):
        return _date(name.split(":", 1)[1])
    return RULES[name]


def expected_customers(con) -> list[dict]:
    spec = load_config("sttm.yaml")
    out = []
    for src, meta in spec["sources"].items():
        # latest version of each key across batches (a later batch can re-send a key)
        for raw in rows(con, f"SELECT * FROM {meta['table']} QUALIFY row_number() OVER "
                             f"(PARTITION BY {meta['key']} ORDER BY _batch_id DESC) = 1"):
            rec = {"source": src, "source_key": raw[meta["key"]]}
            for col, by_src in spec["columns"].items():
                m = by_src[src]
                rec[col] = rule(m["rule"])(raw.get(m.get("from")) if m.get("from") else None)
            out.append(rec)
    return out


def validate_customers(con) -> dict:
    spec = load_config("sttm.yaml")
    actual = rows(con, "SELECT * FROM silver.customer")
    expected = expected_customers(con)
    cols = list(spec["columns"])
    diff = compare_records(expected, actual, ["source", "source_key"], cols, tolerance=None)
    in_both = len(expected) - len(diff.missing_in_right)
    per_column = {c: {"checked": in_both, "mismatches": len(diff.mismatches.get(c, []))} for c in cols}
    return {"target": spec["target"], "records": len(expected), "summary": diff.summary(), "per_column": per_column,
            "ok": diff.ok}


def validate_orders(con) -> dict:
    spec = load_config("sttm.yaml")["orders"]
    expected = []
    for raw in rows(con, "SELECT * FROM bronze.orders"):
        rec = {"order_id": raw["order_id"]}
        for col, m in spec["columns"].items():
            v = raw.get(m["from"])
            r = m["rule"]
            if r == "lower":
                rec[col] = None if _blank(v) else v.strip().lower()
            elif r == "trim":
                rec[col] = None if v is None else v.strip()
            elif r == "decimal2":
                rec[col] = round(float(v), 2)
            else:
                rec[col] = rule(r)(v)
        expected.append(rec)
    actual = rows(con, "SELECT * FROM silver.orders")
    diff = compare_records(expected, actual, ["order_id"], list(spec["columns"]))
    return {"target": spec["target"], "records": len(expected), "summary": diff.summary(), "ok": diff.ok}
