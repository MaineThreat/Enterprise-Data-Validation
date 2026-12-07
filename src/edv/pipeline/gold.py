"""Gold: a Type-2 customer dimension and an orders fact, published only with the supervisor's approval."""

from __future__ import annotations

from datetime import datetime

from edv import defects
from edv.governance.supervisor import Supervisor
from edv.pipeline.warehouse import bulk_insert, load_config

REGION = load_config("reference.yaml")["state_region"]
CRITICAL_DQ_RULES = ("DQ-ORD-STATUS", "DQ-ORD-AMOUNT")


def build(con) -> dict:
    if not con.execute("SELECT 1 FROM gold.dim_customer WHERE customer_sk = -1").fetchone():
        con.execute("INSERT INTO gold.dim_customer VALUES (-1, 'UNKNOWN', 0, 'Unknown', 'Unknown', NULL, NULL, NULL, "
                    "NULL, NULL, NULL, 'UNKNOWN', NULL, TRUE, TIMESTAMP '1900-01-01', NULL)")
    # new golden versions become new dimension rows (surrogate keys never change once issued)
    new = con.execute("""
        SELECT g.* FROM mdm.golden g
        LEFT JOIN gold.dim_customer d ON d.golden_id = g.golden_id AND d.version = g.version
        WHERE d.customer_sk IS NULL ORDER BY g.golden_id, g.version""").fetchall()
    cols = [c[0] for c in con.execute("SELECT * FROM mdm.golden LIMIT 0").description]
    next_sk = con.execute("SELECT COALESCE(MAX(customer_sk), 0) + 1 FROM gold.dim_customer").fetchone()[0]
    dim_rows = []
    for row in new:
        g = dict(zip(cols, row, strict=True))
        dim_rows.append([next_sk, g["golden_id"], g["version"], g["first_name"], g["last_name"], g["dob"], g["email"],
                         g["phone"], g["city"], g["state"], g["postal_code"],
                         REGION.get(g["state"] or "", "UNKNOWN"), g["ssn_last4"], g["is_current"], g["valid_from"],
                         g["valid_to"]])
        next_sk += 1
    bulk_insert(con, "gold.dim_customer", dim_rows)
    # keep current flags and end dates in step with MDM (a version closes when the golden record changes or retires)
    con.execute("""UPDATE gold.dim_customer d SET is_current = g.is_current, valid_to = g.valid_to
                   FROM mdm.golden g WHERE d.golden_id = g.golden_id AND d.version = g.version""")

    # facts are rebuilt so every order carries the customer's current durable key (golden id) and version
    join = "JOIN" if defects.active("gold-drops-orphans") else "LEFT JOIN"
    con.execute("DELETE FROM gold.fact_orders")
    con.execute(f"""
        INSERT INTO gold.fact_orders
        SELECT o.order_id, COALESCE(d.customer_sk, -1), COALESCE(x.golden_id, 'UNKNOWN'), o.order_date, o.amount,
               o.status, o.source, o.batch_id
        FROM silver.orders o
        {join} mdm.xref x ON x.source = o.source AND x.source_key = o.customer_key AND x.active
        LEFT JOIN gold.dim_customer d ON d.golden_id = x.golden_id AND d.is_current""")
    n_dim = con.execute("SELECT count(*) FROM gold.dim_customer").fetchone()[0]
    n_fact = con.execute("SELECT count(*) FROM gold.fact_orders").fetchone()[0]
    return {"dim_rows": n_dim, "new_dim_rows": len(new), "fact_rows": n_fact}


def publish(con, sup: Supervisor, run_id: str, batch: int, env: str, lineage_steps: set[str]) -> dict:
    """Ask the publish agent's supervisor for permission; record the publication with its control totals."""
    s_cnt, s_amt = con.execute("SELECT count(*), COALESCE(sum(amount), 0) FROM silver.orders").fetchone()
    g_cnt, g_amt = con.execute("SELECT count(*), COALESCE(sum(amount), 0) FROM gold.fact_orders").fetchone()
    crit = con.execute("SELECT count(*) FROM silver.dq_exception WHERE rule_id IN "
                       f"({','.join(repr(r) for r in CRITICAL_DQ_RULES)})").fetchone()[0]
    facts = {"env": env, "silver_orders": s_cnt, "gold_orders": g_cnt, "silver_amount": float(s_amt),
             "gold_amount": float(g_amt), "reconciled": s_cnt == g_cnt and s_amt == g_amt,
             "dq_critical_passed": crit == 0, "critical_dq_exceptions": crit,
             "lineage_complete": {"bronze", "silver", "mdm", "gold"} <= lineage_steps}
    d = sup.decide("publish-agent", "PUBLISH_GOLD", f"gold@batch{batch}", facts)
    receipt = sup.record([d], kind="PUBLICATION", run_id=run_id)
    status = {"APPROVED": "PUBLISHED", "ESCALATED": "PENDING_APPROVAL", "DENIED": "BLOCKED"}[d.outcome]
    now = datetime.now()
    for target, cnt, amt in (("gold.fact_orders", g_cnt, g_amt),
                             ("gold.dim_customer", con.execute("SELECT count(*) FROM gold.dim_customer").fetchone()[0],
                              None)):
        con.execute("INSERT INTO audit.publication VALUES (?,?,?,?,?,?,?,?)",
                    [run_id, batch, target, cnt, amt, receipt["receipt_id"], status, now])
    return {"status": status, "decision": d.as_dict(), "receipt_id": receipt["receipt_id"]}
