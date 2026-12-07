"""Regression suite: key metrics of the release candidate against the approved baseline, and repeatability.

Set ``EDV_UPDATE_BASELINE=1`` to write a new baseline after an approved change; the diff then goes through review.
"""

import json
import os
from pathlib import Path

import pytest

from edv.pipeline import runner
from edv.semantic import dax
from edv.validate import dq, mdm_eval

pytestmark = pytest.mark.regression

BASELINE = Path(__file__).with_name("baselines") / "metrics.json"


def _metrics(con, truth) -> dict:
    q = mdm_eval.match_quality(con, truth["record_entity"])
    one = lambda sql: con.execute(sql).fetchall()[0][0]  # noqa: E731
    return {
        "silver_customers": one("SELECT count(*) FROM silver.customer"),
        "golden_records": q["golden_records"],
        "split_people": q["split_people"],
        "overmerged_golden_records": q["overmerged_golden_records"],
        "precision": q["pairwise"]["precision"],
        "recall": q["pairwise"]["recall"],
        "review_tasks": one("SELECT count(*) FROM stewardship.task"),
        "auto_pairs": one("SELECT count(*) FROM mdm.match_pair WHERE band = 'AUTO'"),
        "gold_orders": one("SELECT count(*) FROM gold.fact_orders"),
        "net_revenue": dax.evaluate(con, "Net Revenue")["__total__"],
        "active_customers": dax.evaluate(con, "Active Customers")["__total__"],
        "dq_rules_passed": sum(r.passed for r in dq.run_rules(con)),
    }


@pytest.mark.req("ART-01", "MDM-08", "BI-01")
def test_metrics_match_the_approved_baseline(con, truth):
    got = _metrics(con, truth)
    if os.environ.get("EDV_UPDATE_BASELINE"):
        BASELINE.parent.mkdir(exist_ok=True)
        BASELINE.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
        pytest.skip("baseline updated")
    want = json.loads(BASELINE.read_text())
    diff = {k: (want.get(k), v) for k, v in got.items() if want.get(k) != pytest.approx(v, abs=1e-6)}
    assert not diff, f"metrics moved from the baseline (baseline, now): {diff}"


@pytest.mark.req("MDM-07", "ETL-04")
def test_rerunning_without_new_data_changes_nothing(scratch):
    w, c = scratch
    snap = lambda: (c.execute("SELECT golden_id, version, email, address_line FROM mdm.golden ORDER BY ALL").fetchall(),  # noqa: E731
                    c.execute("SELECT * EXCLUDE (valid_from) FROM mdm.xref WHERE active ORDER BY ALL").fetchall(),
                    c.execute("SELECT order_id, customer_sk, amount FROM gold.fact_orders ORDER BY ALL").fetchall())
    before = snap()
    runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    after = snap()
    assert before[0] == after[0] and before[2] == after[2]
    assert [r[:4] for r in before[1]] == [r[:4] for r in after[1]]
