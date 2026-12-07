"""Standardisation functions used by the Silver layer (the system under test).

The mapping tests in ``edv.validate.sttm`` re-derive each target value with their own, separately written rules;
they do not import this module.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from edv import defects
from edv.pipeline.warehouse import load_config

_REF = load_config("reference.yaml")
STREET_TYPES = _REF["street_types"]
EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")


def name(v: str | None) -> str | None:
    if v is None:
        return None
    v = " ".join(str(v).split())
    return v.title() if v else None


def split_last_first(v: str | None) -> tuple[str | None, str | None]:
    if not v or "," not in v:
        return None, name(v)
    last, first = v.split(",", 1)
    return name(first), name(last)


def iso_date(v: str | None, fmt: str) -> date | None:
    if not v or not str(v).strip():
        return None
    try:
        return datetime.strptime(str(v).strip(), fmt).date()
    except ValueError:
        return None


def email(v: str | None) -> str | None:
    if not v:
        return None
    v = str(v).strip().lower()
    return v if EMAIL_RE.match(v) else None


def phone(v: str | None) -> str | None:
    if not v:
        return None
    if defects.active("sttm-phone-raw"):
        return str(v)
    d = re.sub(r"\D", "", str(v))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    return f"+1{d}" if len(d) == 10 else None


def street(v: str | None) -> str | None:
    if not v:
        return None
    toks = re.sub(r"[.,]", "", str(v)).upper().split()
    if toks and toks[-1] in STREET_TYPES:
        toks[-1] = STREET_TYPES[toks[-1]]
    return " ".join(toks) or None


def upper(v: str | None) -> str | None:
    v = " ".join(str(v).split()).upper() if v else ""
    return v or None


def postal(v: str | None) -> str | None:
    if not v:
        return None
    d = re.sub(r"\D", "", str(v))[:5]
    if not d:
        return None
    if defects.active("zip-leading-zero"):
        return str(int(d))
    return d.zfill(5)


def last4(v: str | None) -> str | None:
    if not v:
        return None
    d = re.sub(r"\D", "", str(v))
    return d[-4:] if len(d) >= 4 else None


def timestamp(v: str | None) -> datetime | None:
    if not v:
        return None
    s = str(v).strip().replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None
