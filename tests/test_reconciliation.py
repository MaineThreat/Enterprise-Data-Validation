"""Layer-by-layer reconciliation from the landing files to Gold."""

import pytest

from edv.validate import recon

pytestmark = pytest.mark.reconciliation


@pytest.mark.req("ETL-05")
def test_every_layer_reconciles_to_the_landing_files(con, ws):
    res = recon.reconcile(con, ws.landing)
    failed = [c for c in res["checks"] if not c["ok"]]
    assert not failed, failed


@pytest.mark.req("ETL-05")
def test_control_totals_match_the_generator(con, ws, truth):
    t = truth["totals"]["through_batch_2"]
    ct = recon.reconcile(con, ws.landing)["control_totals"]
    assert ct["landing_orders"] == ct["gold_orders"] == t["order_count"]
    assert round(ct["landing_amount"], 2) == round(ct["gold_amount"], 2) == t["gross_revenue"]


@pytest.mark.req("ETL-05", "BI-03")
def test_orders_without_a_known_customer_land_on_the_unknown_member(con, truth):
    """Orphan orders are kept and attributed to the unknown member (-1), never dropped."""
    orphans = con.execute("SELECT count(*) FROM gold.fact_orders WHERE customer_sk = -1").fetchall()[0][0]
    assert orphans == truth["totals"]["through_batch_2"]["orphan_orders"]
    assert con.execute("SELECT golden_id, region FROM gold.dim_customer WHERE customer_sk = -1").fetchall() == \
        [("UNKNOWN", "UNKNOWN")]


@pytest.mark.req("CMP-01", "MDM-03")
def test_every_order_is_attributed_to_its_true_person(con, truth):
    """Record level: the golden id on each Gold order is the golden id of the order's true customer."""
    golden_of_entity = {}
    for rec, ent in truth["record_entity"].items():
        s, k = rec.split(":", 1)
        row = con.execute("SELECT golden_id FROM mdm.xref WHERE active AND source = ? AND source_key = ?",
                          [s, k]).fetchall()
        if row:
            golden_of_entity.setdefault(ent, set()).add(row[0][0])
    wrong = []
    for oid, gid in con.execute("SELECT order_id, golden_id FROM gold.fact_orders WHERE golden_id <> 'UNKNOWN'"
                                ).fetchall():
        ent = truth["order_entity"].get(oid)
        if ent is None or gid not in golden_of_entity.get(ent, set()):
            wrong.append(oid)
    assert not wrong, wrong[:10]


@pytest.mark.req("CMP-01")
@pytest.mark.parametrize("sql, failing", [
    ("DELETE FROM gold.fact_orders WHERE order_id = (SELECT min(order_id) FROM gold.fact_orders)",
     "orders: silver rows = gold fact rows"),
    ("UPDATE gold.fact_orders SET amount = amount + 0.01 WHERE order_id = (SELECT min(order_id) FROM gold.fact_orders)",
     "orders: silver amount = gold amount"),
    ("DELETE FROM silver.customer WHERE source = 'erp' AND source_key = (SELECT min(source_key) FROM silver.customer "
     "WHERE source = 'erp')", "erp: distinct landing keys = silver records"),
    ("DELETE FROM bronze.crm WHERE crm_id = (SELECT min(crm_id) FROM bronze.crm)",
     "crm: landing rows = bronze loaded + rejected"),
    ("INSERT INTO gold.fact_orders SELECT * FROM gold.fact_orders LIMIT 1",
     "orders: record-level landing vs gold (missing / extra / duplicate ids)"),
])
def test_each_break_is_located_at_its_layer(scratch, sql, failing):
    w, c = scratch
    c.execute(sql)
    res = recon.reconcile(c, w.landing)
    failed = {x["check"] for x in res["checks"] if not x["ok"]}
    assert failing in failed, failed
