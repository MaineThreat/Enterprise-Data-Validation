"""Semantic model and Power BI outputs against source control totals and approved calculations."""

import io
import json

import pytest

from edv.semantic import dax
from edv.semantic.powerbi import QUERIES, ExecuteQueriesClient, ExportFile, LocalEngine, rows_of, save_export
from edv.validate import bi

pytestmark = pytest.mark.bi


@pytest.mark.req("BI-01", "BI-02", "BI-03")
def test_every_measure_matches_source_totals_and_approved_calculations(con, ws, truth):
    res = bi.validate(LocalEngine(con), con, ws.landing, truth["totals"]["through_batch_2"])
    failed = [c for c in res["checks"] if not c["ok"]]
    assert not failed, failed
    refs = {c["reference"] for c in res["checks"]}
    assert refs == {"source control total", "approved calculation", "expected business outcome"}


@pytest.mark.req("BI-01")
def test_net_revenue_excludes_cancelled_and_returned_orders(con):
    net = dax.evaluate(con, "Net Revenue")["__total__"]
    gross = dax.evaluate(con, "Gross Revenue")["__total__"]
    completed = con.execute("SELECT sum(amount) FROM gold.fact_orders WHERE status = 'COMPLETED'").fetchall()[0][0]
    assert net == pytest.approx(float(completed), abs=0.005) and net < gross


@pytest.mark.uat
@pytest.mark.req("BI-03", "MDM-08")
def test_active_customers_counts_people_not_source_records(con, truth):
    """After stewardship, Active Customers equals the number of real people with a completed order."""
    assert dax.evaluate(con, "Active Customers")["__total__"] == truth["totals"]["through_batch_2"]["active_customers"]


@pytest.mark.req("BI-03")
def test_orphan_revenue_is_visible_as_unknown_region(con, truth):
    by_region = dax.evaluate(con, "Net Revenue", "dim_customer[region]")
    assert by_region["UNKNOWN"] == truth["totals"]["through_batch_2"]["net_revenue_by_region"]["UNKNOWN"]
    assert sum(by_region.values()) == pytest.approx(dax.evaluate(con, "Net Revenue")["__total__"], abs=0.01)


@pytest.mark.req("BI-01")
def test_divide_returns_blank_on_zero(con):
    measures = dict(dax.load_measures(), Zero="CALCULATE(COUNTROWS(fact_orders), fact_orders[status] = \"NONE\")",
                    Ratio="DIVIDE([Net Revenue], [Zero])")
    assert dax.evaluate(con, "Ratio", measures=measures)["__total__"] is None


@pytest.mark.functional
@pytest.mark.req("BI-02")
@pytest.mark.parametrize("expr", ["SUMX(fact_orders, fact_orders[amount])", "CALCULATE(SUM(fact_orders[amount]), "
                                  "FILTER(fact_orders, 1))", "SUM(other[amount])", "[No Such Measure]"])
def test_unsupported_dax_is_refused_not_guessed(con, expr):
    with pytest.raises(dax.Unsupported):
        dax.evaluate(con, "X", measures={"X": expr})


@pytest.mark.req("BI-01")
def test_model_measures_are_the_approved_set():
    assert set(dax.load_measures()) == {"Gross Revenue", "Net Revenue", "Order Count", "Cancelled Orders",
                                        "Cancellation Rate", "Active Customers", "Average Order Value"}


@pytest.mark.integration
@pytest.mark.req("BI-02")
def test_a_saved_power_bi_export_is_validated_the_same_way(con, ws, tmp_path):
    save_export(LocalEngine(con), tmp_path)
    res = bi.validate(ExportFile(tmp_path), con, ws.landing)
    assert res["ok"] and res["engine"] == ExportFile.name


@pytest.mark.req("BI-02")
def test_a_tampered_export_is_caught(con, ws, tmp_path):
    save_export(LocalEngine(con), tmp_path)
    data = json.loads((tmp_path / "totals.json").read_text())
    data["results"][0]["tables"][0]["rows"][0]["[Net Revenue]"] += 100
    (tmp_path / "totals.json").write_text(json.dumps(data))
    res = bi.validate(ExportFile(tmp_path), con, ws.landing)
    assert not res["ok"]
    assert {c["check"] for c in res["checks"] if not c["ok"]} >= {"Net Revenue"}


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.mark.req("BI-02")
def test_execute_queries_client_sends_the_documented_request(con):
    sent = []

    def opener(req, timeout):
        sent.append(req)
        q = json.loads(req.data)["queries"][0]["query"]
        return _Resp(json.dumps(dax.run_query(con, q)).encode())

    client = ExecuteQueriesClient("ds-123", token="t0ken", opener=opener)
    rows = rows_of(client.query(QUERIES["totals"]))
    req = sent[0]
    assert req.full_url == "https://api.powerbi.com/v1.0/myorg/datasets/ds-123/executeQueries"
    assert req.get_method() == "POST" and req.headers["Authorization"] == "Bearer t0ken"
    assert rows[0]["[Order Count]"] == dax.evaluate(con, "Order Count")["__total__"]


@pytest.mark.req("BI-02")
def test_execute_queries_errors_are_raised(monkeypatch):
    client = ExecuteQueriesClient("ds", token="x", opener=lambda req, timeout: _Resp(b'{"error": {"code": "DAX"}}'))
    with pytest.raises(RuntimeError, match="executeQueries failed"):
        client.query(QUERIES["totals"])
    monkeypatch.delenv("PBI_ACCESS_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="PBI_ACCESS_TOKEN"):
        ExecuteQueriesClient("ds")
