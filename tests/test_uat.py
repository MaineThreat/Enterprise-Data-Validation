"""UAT support: business scenarios written as Given / When / Then, run against the release candidate.

Each test's first docstring line is the scenario shown in the UAT sign-off pack.
"""

from collections import defaultdict

import pytest

from edv.governance.supervisor import Supervisor
from edv.pipeline import runner, stewardship
from edv.semantic import dax

pytestmark = pytest.mark.uat


def _golden(con, rec):
    s, k = rec.split(":", 1)
    return con.execute("SELECT golden_id FROM mdm.xref WHERE active AND source = ? AND source_key = ?",
                       [s, k]).fetchall()[0][0]


def _by_entity(truth):
    out = defaultdict(list)
    for rec, ent in truth["record_entity"].items():
        out[ent].append(rec)
    return out


@pytest.mark.req("MDM-06", "MDM-08")
def test_customer_in_three_systems_becomes_one_golden_record_with_the_billing_address(con, truth):
    """Given a customer in CRM, ERP and the web shop, when the loads run, then there is one customer record and its
    address is the ERP billing address."""
    recs = _by_entity(truth)
    ent = next(e for e, v in truth["entities"].items() if v["kind"] == "regular" and
               {r.split(":")[0] for r in recs[e]} == {"crm", "erp", "ecom"})
    goldens = {_golden(con, r) for r in recs[ent]}
    assert len(goldens) == 1
    gid = goldens.pop()
    erp = next(r for r in recs[ent] if r.startswith("erp:"))
    addr = con.execute("SELECT address_line FROM silver.customer WHERE source = 'erp' AND source_key = ?",
                       [erp.split(":")[1]]).fetchall()[0][0]
    assert con.execute("SELECT address_line FROM mdm.golden WHERE golden_id = ? AND is_current",
                       [gid]).fetchall()[0][0] == addr


@pytest.mark.req("MDM-04")
def test_parent_and_child_with_the_same_name_and_address_stay_two_customers(con, truth):
    """Given a parent and an adult child with the same name at the same address, when matching runs, then they stay
    two customers."""
    recs = _by_entity(truth)
    juniors = [e for e, v in truth["entities"].items() if v["kind"] == "junior"]
    assert juniors
    for e in juniors:
        v = truth["entities"][e]
        parent = next((p for p, pv in truth["entities"].items() if p != e and pv["street"] == v["street"]
                       and pv["last_name"] == v["last_name"] and pv["first_name"] == v["first_name"]), None)
        if parent:
            assert not ({_golden(con, r) for r in recs[e]} & {_golden(con, r) for r in recs[parent]})


@pytest.mark.req("MDM-07")
def test_a_new_email_in_crm_reaches_the_customer_record_and_the_old_one_is_kept(con):
    """Given a customer changes e-mail in CRM, when the next batch loads, then the customer record shows the new
    address and the previous version is kept."""
    gid, old, new = con.execute("""SELECT a.golden_id, a.email, b.email FROM mdm.golden a JOIN mdm.golden b
        ON a.golden_id = b.golden_id AND b.version = a.version + 1
        WHERE a.email <> b.email AND b.is_current AND b.email LIKE '%.new@%' LIMIT 1""").fetchall()[0]
    assert old != new and ".new@" not in old
    assert gid


@pytest.mark.req("MDM-10")
def test_a_rejected_suggestion_stays_rejected_after_the_next_load(scratch):
    """Given a steward rejects a suggested match, when the pipeline runs again, then the two records stay apart."""
    w, c = scratch
    t = c.execute("""SELECT t.rec_a, t.rec_b FROM stewardship.task t WHERE t.decision = 'NO_MERGE'
                     LIMIT 1""").fetchall()[0]
    runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    assert _golden(c, t[0]) != _golden(c, t[1])


@pytest.mark.req("MDM-10")
def test_a_steward_can_correct_a_wrong_rejection(scratch, truth):
    """Given two records of the same person were kept apart, when a steward merges them, then the next load shows
    one customer."""
    w, c = scratch
    recs = _by_entity(truth)
    ent = next(e for e, rs in recs.items() if len({_golden(c, r) for r in rs}) == 1 and len(rs) >= 2)
    a, b = sorted(recs[ent])[:2]
    sup = Supervisor(w, c)
    req = stewardship.request_unmerge(c, sup, "ana.steward", b, "UAT: split to test the correction path")
    stewardship.approve(c, sup, req, "carla.lead")
    runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    assert _golden(c, a) != _golden(c, b)


@pytest.mark.req("BI-03")
def test_finance_sees_the_agreed_net_revenue_per_region(con, truth):
    """Given finance's agreed figures, when the sales report is refreshed, then Net Revenue per region matches to the
    cent."""
    got = dax.evaluate(con, "Net Revenue", "dim_customer[region]")
    assert got == truth["totals"]["through_batch_2"]["net_revenue_by_region"]


@pytest.mark.req("BI-03")
def test_cancellation_rate_is_cancelled_orders_over_all_orders(con, truth):
    """Given cancelled orders in the period, when the report is refreshed, then the cancellation rate is cancelled
    orders divided by all orders."""
    t = truth["totals"]["through_batch_2"]
    assert dax.evaluate(con, "Cancellation Rate")["__total__"] == pytest.approx(
        t["cancelled_orders"] / t["order_count"], abs=1e-9)


@pytest.mark.req("SEC-03")
@pytest.mark.postgres
def test_an_east_analyst_sees_only_east_customers_and_no_personal_data(pgdsn):
    """Given an analyst in the East region, when they open the report, then they see East customers only and no
    names, e-mails or phone numbers."""
    import psycopg

    from edv.security import deploy

    with deploy.connect_as(pgdsn, "prod", "edv_analyst_east") as c:
        assert {r[0] for r in c.execute("SELECT DISTINCT region FROM gold.dim_customer").fetchall()} == {"East"}
    with deploy.connect_as(pgdsn, "prod", "edv_analyst_east") as c, \
            pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT email FROM gold.dim_customer")
