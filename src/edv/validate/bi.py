"""BI testing: semantic-model measures and Power BI outputs against three independent references.

1. Source control totals, computed from the landing files with the csv module (no pipeline code involved).
2. Approved calculations, written directly in SQL against Gold from the business definitions in docs/bi-test-plan.md.
3. Expected business outcomes from the generator's ground truth (net revenue per region, to the cent).
"""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

from edv.semantic.powerbi import QUERIES, rows_of


def source_control_totals(landing: Path) -> dict:
    gross, net, n, cancelled = Decimal(0), Decimal(0), 0, 0
    for f in sorted((landing / "orders").glob("batch_*.csv")):
        with f.open() as fh:
            for r in csv.DictReader(fh):
                amt = Decimal(r["amount"])
                status = r["status"].strip().upper()
                n += 1
                gross += amt
                net += amt if status == "COMPLETED" else 0
                cancelled += status == "CANCELLED"
    return {"Order Count": n, "Gross Revenue": float(gross), "Net Revenue": float(net), "Cancelled Orders": cancelled,
            "Cancellation Rate": cancelled / n if n else None}


def approved_sql(con) -> dict:
    base = "FROM gold.fact_orders f LEFT JOIN gold.dim_customer d ON d.customer_sk = f.customer_sk"
    by_region = {r[0]: {"Net Revenue": float(r[1]), "Order Count": r[2], "Active Customers": r[3]}
                 for r in con.execute(f"""
        SELECT d.region, COALESCE(sum(f.amount) FILTER (WHERE f.status = 'COMPLETED'), 0), count(*),
               count(DISTINCT f.golden_id) FILTER (WHERE f.status = 'COMPLETED' AND f.golden_id <> 'UNKNOWN')
        {base} GROUP BY 1""").fetchall()}
    total_active = con.execute("SELECT count(DISTINCT golden_id) FROM gold.fact_orders WHERE status = 'COMPLETED' "
                               "AND golden_id <> 'UNKNOWN'").fetchall()[0][0]
    return {"by_region": by_region, "Active Customers": total_active}


def _close(a, b, tol=0.005) -> bool:
    if a is None or b is None:
        return a is b
    return abs(float(a) - float(b)) <= tol


def validate(engine, con, landing: Path, truth_totals: dict | None = None) -> dict:
    totals = rows_of(engine.query(QUERIES["totals"]))[0]
    regions = {r["dim_customer[region]"]: r for r in rows_of(engine.query(QUERIES["by_region"]))}
    src = source_control_totals(landing)
    appr = approved_sql(con)
    checks = []

    def add(ref, name, expected, actual, tol=0.005):
        checks.append({"reference": ref, "check": name, "expected": expected, "actual": actual,
                       "ok": _close(expected, actual, tol)})

    for m in ("Order Count", "Gross Revenue", "Net Revenue", "Cancelled Orders"):
        add("source control total", m, src[m], totals[f"[{m}]"])
    add("source control total", "Cancellation Rate", src["Cancellation Rate"], totals["[Cancellation Rate]"], 1e-9)
    add("approved calculation", "Active Customers", appr["Active Customers"], totals["[Active Customers]"])
    for reg, exp in sorted(appr["by_region"].items()):
        got = regions.get(reg, {})
        for m in ("Net Revenue", "Order Count", "Active Customers"):
            add("approved calculation", f"{m} [{reg}]", exp[m], got.get(f"[{m}]"))
    add("approved calculation", "regions sum to total Net Revenue", totals["[Net Revenue]"],
        round(sum(r["[Net Revenue]"] or 0 for r in regions.values()), 2))
    if truth_totals:
        for reg, amt in truth_totals["net_revenue_by_region"].items():
            add("expected business outcome", f"Net Revenue [{reg}]", amt, (regions.get(reg) or {}).get("[Net Revenue]"))
        add("expected business outcome", "Net Revenue (total)", truth_totals["net_revenue"], totals["[Net Revenue]"])
    return {"engine": engine.name, "ok": all(c["ok"] for c in checks), "checks": checks, "totals": totals,
            "by_region": regions}
