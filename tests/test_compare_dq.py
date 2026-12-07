"""Record-level and column-level comparison, and the data-quality rule engine."""

import pytest

from edv.pipeline.warehouse import load_config
from edv.validate import dq
from edv.validate.compare import compare_columns, compare_records

LEFT = [{"id": 1, "name": "Ana", "amt": 10.0}, {"id": 2, "name": "Ben", "amt": 20.0}, {"id": 3, "name": "Cy", "amt": 5.0}]


@pytest.mark.functional
@pytest.mark.req("CMP-01")
def test_record_compare_finds_missing_extra_duplicate_and_changed():
    right = [{"id": 1, "name": "Ana", "amt": 10.001}, {"id": 2, "name": "Bob", "amt": 20.0},
             {"id": 4, "name": "Di", "amt": 1.0}, {"id": 4, "name": "Di", "amt": 1.0}]
    d = compare_records(LEFT, right, ["id"])
    assert d.missing_in_right == [(3,)]
    assert d.extra_in_right == [(4,)]
    assert d.duplicate_keys_right == [(4,)]
    assert [m[0] for m in d.mismatches["name"]] == [(2,)]
    assert "amt" not in d.mismatches, "differences within the 0.005 tolerance are equal"
    assert d.matched == 1 and not d.ok


@pytest.mark.functional
@pytest.mark.req("CMP-01")
def test_record_compare_identical_sets_are_ok():
    assert compare_records(LEFT, [dict(r) for r in reversed(LEFT)], ["id"]).ok


@pytest.mark.functional
@pytest.mark.req("CMP-02")
def test_column_compare_reports_each_measure_that_differs():
    right = [dict(r) for r in LEFT]
    right[2]["name"] = None
    right[0]["amt"] = 11.0
    res = compare_columns(LEFT, right, ["name", "amt"])
    assert set(res["differences"]["name"]) >= {"nulls", "distinct", "fingerprint"}
    assert res["differences"]["amt"]["sum"] == (35.0, 36.0)
    assert not res["ok"]
    assert compare_columns(LEFT, LEFT, ["name", "amt"])["ok"]


@pytest.mark.dq
@pytest.mark.req("CMP-03")
def test_rules_cover_every_quality_dimension():
    dims = {r["dimension"] for r in load_config("dq_rules.yaml")["rules"]}
    assert dims == {"completeness", "validity", "consistency", "uniqueness", "integrity", "business_rule"}


@pytest.mark.dq
@pytest.mark.req("CMP-03")
def test_all_quality_rules_pass_on_the_release_candidate(con):
    results = dq.run_rules(con)
    failed = [(r.rule_id, r.failing_rows, r.sample[:1]) for r in results if not r.passed]
    assert not failed


@pytest.mark.dq
@pytest.mark.req("CMP-03")
@pytest.mark.parametrize("rule_id, sql", [
    ("DQ-V01", "UPDATE silver.customer SET postal_code = '2134' WHERE source_key = (SELECT min(source_key) FROM "
               "silver.customer WHERE source = 'crm') AND source = 'crm'"),
    ("DQ-V04", "UPDATE silver.orders SET status = 'SHIPPED' WHERE order_id = (SELECT min(order_id) FROM silver.orders)"),
    ("DQ-U02", "INSERT INTO gold.fact_orders SELECT * FROM gold.fact_orders LIMIT 1"),
    ("DQ-R01", "UPDATE gold.fact_orders SET customer_sk = 999999 WHERE order_id = (SELECT min(order_id) FROM "
               "gold.fact_orders)"),
    ("DQ-K01", "UPDATE gold.dim_customer SET region = 'West' WHERE state = 'MD'"),
    ("DQ-R03", "INSERT INTO silver.customer SELECT 'crm', 'C999999', first_name, last_name, dob, email, phone, "
               "address_line, city, state, postal_code, ssn_last4, updated_at, batch_id FROM silver.customer LIMIT 1"),
    ("DQ-B02", "UPDATE gold.fact_orders SET order_date = DATE '2099-01-01' WHERE order_id = (SELECT min(order_id) "
               "FROM gold.fact_orders)"),
])
def test_each_rule_detects_a_planted_violation(scratch, rule_id, sql):
    _, c = scratch
    c.execute(sql)
    res = {r.rule_id: r for r in dq.run_rules(c)}
    assert not res[rule_id].passed and res[rule_id].failing_rows >= 1
