"""Layer-by-layer reconciliation: landing files -> Bronze (+ rejects) -> Silver -> MDM crosswalk -> Gold.

Landing files are read here with the csv module, independently of the pipeline, so the control totals come from the
source of record and not from the pipeline's own bookkeeping.
"""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from edv.validate.compare import compare_records

KEYS = {"crm": "crm_id", "erp": "erp_cust_no", "ecom": "ecom_user_id"}


def landing_totals(landing: Path) -> dict:
    out: dict = {"customers": {}, "orders": {"rows": 0, "amount": Decimal("0"), "ids": set()}}
    for src, key in KEYS.items():
        keys = set()
        n = 0
        for f in sorted((landing / src).glob("batch_*.csv")):
            with f.open() as fh:
                for r in csv.DictReader(fh):
                    n += 1
                    if r[key]:
                        keys.add(r[key])
        out["customers"][src] = {"rows": n, "distinct_keys": len(keys), "keys": keys}
    for f in sorted((landing / "orders").glob("batch_*.csv")):
        with f.open() as fh:
            for r in csv.DictReader(fh):
                out["orders"]["rows"] += 1
                out["orders"]["amount"] += Decimal(r["amount"])
                out["orders"]["ids"].add(r["order_id"])
    return out


def reconcile(con, landing: Path) -> dict:
    lt = landing_totals(landing)
    checks = []

    def check(name, expected, actual, layer_from, layer_to):
        checks.append({"check": name, "from": layer_from, "to": layer_to, "expected": _num(expected),
                       "actual": _num(actual), "difference": _num(actual - expected) if _isnum(expected) else None,
                       "ok": expected == actual})

    for src in KEYS:
        loaded = con.execute(f"SELECT count(*) FROM bronze.{src}").fetchall()[0][0]
        rejected = con.execute("SELECT count(*) FROM bronze.rejects WHERE source = ?", [src]).fetchall()[0][0]
        check(f"{src}: landing rows = bronze loaded + rejected", lt["customers"][src]["rows"], loaded + rejected,
              "landing", "bronze")
        silver = con.execute("SELECT count(*) FROM silver.customer WHERE source = ?", [src]).fetchall()[0][0]
        check(f"{src}: distinct landing keys = silver records", lt["customers"][src]["distinct_keys"], silver,
              "landing", "silver")
        linked = con.execute("SELECT count(DISTINCT source_key) FROM mdm.xref WHERE active AND source = ?",
                             [src]).fetchall()[0][0]
        check(f"{src}: silver records = crosswalk links", silver, linked, "silver", "mdm")
    o = lt["orders"]
    b_rows = con.execute("SELECT count(*) FROM bronze.orders").fetchall()[0][0]
    b_rej = con.execute("SELECT count(*) FROM bronze.rejects WHERE source = 'orders'").fetchall()[0][0]
    check("orders: landing rows = bronze loaded + rejected", o["rows"], b_rows + b_rej, "landing", "bronze")
    s_rows, s_amt = con.execute("SELECT count(*), COALESCE(sum(amount), 0) FROM silver.orders").fetchall()[0]
    g_rows, g_amt = con.execute("SELECT count(*), COALESCE(sum(amount), 0) FROM gold.fact_orders").fetchall()[0]
    check("orders: landing rows = silver rows", o["rows"], s_rows, "landing", "silver")
    check("orders: landing amount = silver amount", o["amount"], Decimal(s_amt), "landing", "silver")
    check("orders: silver rows = gold fact rows", s_rows, g_rows, "silver", "gold")
    check("orders: silver amount = gold amount", Decimal(s_amt), Decimal(g_amt), "silver", "gold")

    # record level: every landing order id reaches Gold exactly once
    gold_ids = [{"order_id": r[0]} for r in con.execute("SELECT order_id FROM gold.fact_orders").fetchall()]
    diff = compare_records([{"order_id": i} for i in sorted(o["ids"])], gold_ids, ["order_id"], [])
    record_level = diff.summary()
    checks.append({"check": "orders: record-level landing vs gold (missing / extra / duplicate ids)", "from": "landing",
                   "to": "gold", "expected": 0,
                   "actual": len(diff.missing_in_right) + len(diff.extra_in_right) + len(diff.duplicate_keys_right),
                   "difference": None, "ok": diff.ok})
    by_status = {r[0]: {"rows": r[1], "amount": float(r[2])} for r in con.execute(
        "SELECT status, count(*), sum(amount) FROM gold.fact_orders GROUP BY 1 ORDER BY 1").fetchall()}
    return {"ok": all(c["ok"] for c in checks), "checks": checks, "record_level_orders": record_level,
            "gold_by_status": by_status,
            "control_totals": {"landing_orders": o["rows"], "landing_amount": float(o["amount"]),
                               "gold_orders": g_rows, "gold_amount": float(g_amt)}}


def _isnum(v):
    return isinstance(v, (int, float, Decimal))


def _num(v):
    return float(v) if isinstance(v, Decimal) else v
