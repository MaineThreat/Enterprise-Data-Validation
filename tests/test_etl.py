"""Historical and incremental pipelines: load tracking, watermarks, rejects, restart and recovery, lineage, Gold
publication."""

import csv

import pytest

from edv.pipeline import bronze, runner
from edv.pipeline.warehouse import sha256_file
from edv.validate import lineage, recon

pytestmark = pytest.mark.etl


def _count(c, table, where="1=1", params=()):
    return c.execute(f"SELECT count(*) FROM {table} WHERE {where}", list(params)).fetchall()[0][0]


def _snapshot(c):
    return {t: _count(c, t) for t in ("bronze.crm", "bronze.erp", "bronze.ecom", "bronze.orders",
                                      "silver.customer", "silver.orders", "gold.fact_orders")}


@pytest.mark.integration
@pytest.mark.req("ETL-01", "ETL-02")
def test_historical_then_incremental_runs_are_recorded(con):
    modes = [r[0] for r in con.execute("SELECT mode FROM audit.run WHERE status = 'SUCCEEDED' "
                                       "ORDER BY started_at").fetchall()]
    assert modes[0] == "HISTORICAL" and "INCREMENTAL" in modes and "STEWARDSHIP" in modes
    assert con.execute("SELECT DISTINCT last_batch FROM audit.watermark").fetchall() == [(2,)]


@pytest.mark.integration
@pytest.mark.req("ETL-03")
def test_load_log_records_file_checksums_and_row_counts(con, ws):
    for _run_id, batch, source, file, digest, rows_in, loaded, rejected in con.execute(
            "SELECT run_id, batch_id, source, file, file_sha256, rows_in, rows_loaded, rows_rejected "
            "FROM audit.load_log").fetchall():
        path = ws.landing / source / file
        assert digest == sha256_file(path), path
        with path.open() as fh:
            assert rows_in == sum(1 for _ in csv.DictReader(fh))
        assert rows_in == loaded + rejected
        assert loaded == _count(con, f"bronze.{source}", "_batch_id = ? AND _source_file = ?", (batch, file))


@pytest.mark.req("ETL-03", "ETL-05")
def test_planted_bad_rows_are_rejected_and_reconcile(scratch):
    w, c = scratch
    src = w.landing / "crm" / "batch_002.csv"
    rows = list(csv.DictReader(src.open()))
    bad = [dict(rows[0], crm_id=""), dict(rows[1]), dict(rows[2], crm_id="C900001")]
    with (w.landing / "crm" / "batch_003.csv").open("w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows([rows[1]] + bad)
    runner.run(w, 3, con=c)
    rej = c.execute("SELECT reason, row_num FROM bronze.rejects WHERE batch_id = 3 ORDER BY row_num").fetchall()
    assert rej == [("missing business key", 3), ("duplicate business key in file", 4)]
    assert recon.reconcile(c, w.landing)["ok"]


@pytest.mark.req("ETL-02")
def test_reloading_a_loaded_batch_is_refused_and_changes_nothing(scratch):
    w, c = scratch
    before = _snapshot(c)
    with pytest.raises(runner.RunFailed) as exc:
        runner.run(w, 2, con=c)
    assert isinstance(exc.value.cause, bronze.AlreadyLoaded)
    assert _snapshot(c) == before
    assert c.execute("SELECT status FROM audit.run WHERE run_id = ?", [exc.value.run_id]).fetchall() == [("FAILED",)]


@pytest.mark.regression
@pytest.mark.req("ETL-02")
def test_forced_reload_replaces_rows_instead_of_duplicating(scratch):
    w, c = scratch
    before = _snapshot(c)
    runner.run(w, 2, con=c, force=True)
    assert _snapshot(c) == before
    assert recon.reconcile(c, w.landing)["ok"]


@pytest.mark.req("ETL-01")
def test_schema_drift_stops_the_load(scratch):
    w, c = scratch
    src = w.landing / "erp" / "batch_002.csv"
    lines = src.read_text().splitlines()
    lines[0] = lines[0].replace("tax_id", "tax_identifier")
    (w.landing / "erp" / "batch_003.csv").write_text("\n".join(lines) + "\n")
    with pytest.raises(runner.RunFailed) as exc:
        runner.run(w, 3, con=c)
    assert isinstance(exc.value.cause, bronze.SchemaDrift) and exc.value.step == "bronze"
    assert _count(c, "audit.watermark", "source = 'erp' AND last_batch = 3") == 0


@pytest.mark.system
@pytest.mark.req("ETL-04")
def test_failed_run_resumes_from_the_failed_step_without_duplicates(scratch):
    """A failure part-way through Silver leaves partial rows; the resumed run must not double them."""
    w, c = scratch
    with pytest.raises(runner.RunFailed) as exc:
        runner.run(w, 2, con=c, force=True, fail_at="silver")
    run_id = exc.value.run_id
    steps = dict(c.execute("SELECT step, status FROM audit.checkpoint WHERE run_id = ?", [run_id]).fetchall())
    assert steps == {"bronze": "DONE", "silver": "FAILED"}
    out = runner.run(w, 2, con=c, resume=run_id)
    assert out["skipped_steps"] == ["bronze"]
    assert c.execute("SELECT status, resumed_from FROM audit.run WHERE run_id = ?", [run_id]).fetchall() == \
        [("SUCCEEDED", "bronze")]
    assert _count(c, "silver.orders", "batch_id = 2") == _count(c, "bronze.orders", "_batch_id = 2")
    assert recon.reconcile(c, w.landing)["ok"]
    assert out["publish"]["status"] == "PUBLISHED"


@pytest.mark.req("ETL-04")
@pytest.mark.parametrize("step", ["mdm", "gold", "publish"])
def test_failure_at_any_later_step_is_recoverable(scratch, step):
    w, c = scratch
    with pytest.raises(runner.RunFailed) as exc:
        runner.run(w, 2, con=c, steps=("mdm", "gold", "publish"), fail_at=step)
    out = runner.run(w, 2, con=c, resume=exc.value.run_id)
    assert out["publish"]["status"] == "PUBLISHED"
    assert recon.reconcile(c, w.landing)["ok"]


@pytest.mark.req("ETL-04")
def test_a_successful_run_cannot_be_resumed(scratch):
    w, c = scratch
    run_id = c.execute("SELECT run_id FROM audit.run WHERE status = 'SUCCEEDED' LIMIT 1").fetchall()[0][0]
    with pytest.raises(ValueError, match="already succeeded"):
        runner.run(w, 1, resume=run_id, con=c)


@pytest.mark.req("ETL-06")
def test_lineage_traces_every_published_table_to_landing(con):
    res = lineage.check(con)
    assert res["ok"], res
    assert res["steps_recorded"] == sorted(lineage.REQUIRED_STEPS)


@pytest.mark.req("ETL-06")
def test_lineage_records_versioned_transforms(con):
    refs = {r[0]: r[1] for r in con.execute("SELECT step, transform_ref FROM audit.lineage").fetchall()}
    assert refs["silver"].startswith("config/sttm.yaml@") and refs["mdm"].startswith("config/mdm.yaml@")


@pytest.mark.req("ETL-07", "GOV-02")
def test_gold_publications_carry_a_receipt_and_control_totals(con):
    rows = con.execute("SELECT batch_id, target, row_count, control_amount, receipt_id, status FROM audit.publication "
                       "WHERE target = 'gold.fact_orders' ORDER BY ts").fetchall()
    assert rows and all(r[4] for r in rows)
    assert rows[-1][5] == "PUBLISHED"
    assert rows[-1][2] == _count(con, "gold.fact_orders")


@pytest.mark.req("ETL-07", "GOV-01")
def test_publication_is_blocked_when_gold_does_not_reconcile(scratch):
    w, c = scratch
    c.execute("DELETE FROM gold.fact_orders WHERE order_id = (SELECT min(order_id) FROM gold.fact_orders)")
    out = runner.run(w, 2, con=c, steps=("publish",))
    assert out["publish"]["status"] == "BLOCKED"
    assert any("reconcil" in r for r in out["publish"]["decision"]["reasons"])


@pytest.mark.req("ETL-07")
def test_publication_needs_complete_lineage(scratch):
    w, c = scratch
    c.execute("DELETE FROM audit.lineage WHERE step = 'mdm'")
    out = runner.run(w, 2, con=c, steps=("publish",))
    assert out["publish"]["status"] == "BLOCKED"
