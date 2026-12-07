"""Exception queue, stewardship decisions, overrides, merge and unmerge, approvals and audit history."""

import json

import pytest

from edv.governance.supervisor import NotAuthorised, Supervisor
from edv.pipeline import runner, stewardship
from edv.validate import mdm_eval

pytestmark = [pytest.mark.stewardship, pytest.mark.mdm]


@pytest.mark.req("MDM-09")
def test_ambiguous_pairs_are_queued_never_auto_merged(con):
    auto_on_review = con.execute("""SELECT count(*) FROM governance.decision d JOIN mdm.match_pair p
        ON d.subject = p.rec_a || '|' || p.rec_b
        WHERE d.actor = 'match-agent' AND d.action = 'AUTO_MERGE' AND p.band <> 'AUTO'""").fetchall()[0][0]
    assert auto_on_review == 0
    unqueued = con.execute("""SELECT count(*) FROM mdm.match_pair p WHERE p.band = 'REVIEW' AND NOT EXISTS (
        SELECT 1 FROM stewardship.task t WHERE t.rec_a = p.rec_a AND t.rec_b = p.rec_b)""").fetchall()[0][0]
    assert unqueued == 0
    assert con.execute("SELECT count(*) FROM mdm.match_pair WHERE band = 'REVIEW'").fetchall()[0][0] > 0


@pytest.mark.req("MDM-10")
def test_queue_is_cleared_and_decisions_are_receipted(con):
    assert con.execute("SELECT count(*) FROM stewardship.task WHERE status = 'OPEN'").fetchall()[0][0] == 0
    missing = con.execute("SELECT count(*) FROM stewardship.task WHERE status = 'DECIDED' AND receipt_id IS NULL"
                          ).fetchall()[0][0]
    assert missing == 0


@pytest.mark.req("MDM-10", "GOV-01")
def test_a_user_without_the_steward_role_cannot_decide(scratch):
    w, c = scratch
    sup = Supervisor(w, c)
    task = c.execute("SELECT task_id FROM stewardship.task LIMIT 1").fetchall()[0][0]
    c.execute("UPDATE stewardship.task SET status = 'OPEN' WHERE task_id = ?", [task])
    with pytest.raises(NotAuthorised):
        stewardship.decide_match(c, sup, task, "dana.release", "MERGE")
    with pytest.raises(NotAuthorised):
        stewardship.decide_match(c, sup, task, "mallory", "MERGE")


def _pick_multi_member(c):
    return c.execute("""SELECT golden_id FROM mdm.golden WHERE is_current AND member_count >= 3
                        ORDER BY golden_id LIMIT 1""").fetchall()[0][0]


@pytest.mark.req("MDM-12", "MDM-13")
def test_override_needs_a_second_person_wins_survivorship_and_is_audited(scratch):
    w, c = scratch
    sup = Supervisor(w, c)
    gid = _pick_multi_member(c)
    req = stewardship.request_override(c, sup, "ana.steward", gid, "email", "verified@example.org",
                                       "customer confirmed by phone")
    with pytest.raises(stewardship.MakerCheckerViolation):
        stewardship.approve(c, sup, req, "ana.steward")
    with pytest.raises(NotAuthorised):
        stewardship.approve(c, sup, req, "ben.steward")  # a steward is not a steward lead
    rid = stewardship.approve(c, sup, req, "carla.lead")
    runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    email, prov = c.execute("SELECT email, provenance FROM mdm.golden WHERE golden_id = ? AND is_current",
                            [gid]).fetchall()[0]
    assert email == "verified@example.org"
    assert json.loads(prov)["email"] == f"override:{req}"
    ev = c.execute("SELECT actor, receipt_id FROM mdm.audit_history WHERE action = 'OVERRIDE' AND golden_id = ?",
                   [gid]).fetchall()
    assert ev == [("carla.lead", rid)]
    assert mdm_eval.survivorship(c)["ok"], "the oracle applies approved overrides too"


@pytest.mark.regression
@pytest.mark.req("MDM-12")
def test_override_survives_later_runs(scratch):
    w, c = scratch
    sup = Supervisor(w, c)
    gid = _pick_multi_member(c)
    req = stewardship.request_override(c, sup, "ana.steward", gid, "phone", "+14105550199", "verified")
    stewardship.approve(c, sup, req, "carla.lead")
    for _ in range(2):
        runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    assert c.execute("SELECT phone FROM mdm.golden WHERE golden_id = ? AND is_current", [gid]).fetchall()[0][0] == \
        "+14105550199"
    assert c.execute("SELECT phone FROM gold.dim_customer WHERE golden_id = ? AND is_current",
                     [gid]).fetchall()[0][0] == "+14105550199"


@pytest.mark.req("MDM-11", "MDM-13")
def test_unmerge_detaches_a_record_keeps_history_and_is_audited(scratch):
    w, c = scratch
    sup = Supervisor(w, c)
    gid = _pick_multi_member(c)
    members = [r[0] for r in c.execute("SELECT source || ':' || source_key FROM mdm.xref WHERE active AND "
                                       "golden_id = ? ORDER BY 1", [gid]).fetchall()]
    victim = members[-1]
    req = stewardship.request_unmerge(c, sup, "ben.steward", victim, "different person per phone call")
    with pytest.raises(stewardship.MakerCheckerViolation):
        stewardship.approve(c, sup, req, "ben.steward")
    stewardship.approve(c, sup, req, "carla.lead")
    runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    new_gid = c.execute("SELECT golden_id FROM mdm.xref WHERE active AND source || ':' || source_key = ?",
                        [victim]).fetchall()[0][0]
    assert new_gid != gid
    assert c.execute("SELECT member_count FROM mdm.golden WHERE golden_id = ? AND is_current",
                     [gid]).fetchall()[0][0] == len(members) - 1
    old_link = c.execute("SELECT count(*) FROM mdm.xref WHERE NOT active AND golden_id = ? AND "
                         "source || ':' || source_key = ?", [gid, victim]).fetchall()[0][0]
    assert old_link == 1, "the previous link is kept as history"
    ev = c.execute("SELECT actor, receipt_id FROM mdm.audit_history WHERE action = 'UNMERGE' AND record_key = ?",
                   [victim]).fetchall()
    assert len(ev) == 1 and ev[0][0] == "carla.lead" and ev[0][1]
    # the unmerge holds on the next run although the match rules would merge the record again
    runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    assert c.execute("SELECT golden_id FROM mdm.xref WHERE active AND source || ':' || source_key = ?",
                     [victim]).fetchall()[0][0] == new_gid


@pytest.mark.req("MDM-11")
def test_steward_merge_joins_records_the_matcher_kept_apart(scratch, truth):
    w, c = scratch
    sup = Supervisor(w, c)
    pair = c.execute("""SELECT p.rec_a, p.rec_b FROM mdm.match_pair p
        JOIN mdm.xref a ON a.active AND a.source || ':' || a.source_key = p.rec_a
        JOIN mdm.xref b ON b.active AND b.source || ':' || b.source_key = p.rec_b
        WHERE p.band = 'NO_MATCH' AND a.golden_id <> b.golden_id ORDER BY p.confidence DESC LIMIT 1""").fetchall()[0]
    c.execute("INSERT INTO stewardship.task VALUES ('T-manual', 'MATCH_REVIEW', ?, ?, 0.5, 'MANUAL', 'OPEN', "
              "now(), NULL, NULL, NULL, NULL)", list(pair))
    stewardship.decide_match(c, sup, "T-manual", "ana.steward", "MERGE")
    runner.run(w, 2, steps=("mdm", "gold", "publish"), con=c)
    g = c.execute("SELECT count(DISTINCT golden_id) FROM mdm.xref WHERE active AND source || ':' || source_key IN "
                  "(?, ?)", list(pair)).fetchall()[0][0]
    assert g == 1
    retired = c.execute("SELECT count(*) FROM mdm.audit_history WHERE action = 'MERGE'").fetchall()[0][0]
    assert retired >= 1
