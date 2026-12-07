"""Supervisory authority over autonomous decisions, and the signed, hash-chained receipt ledger."""

import json
import shutil

import pytest

from edv.governance import supervisor as supmod
from edv.governance.receipts import KeyStore, verify_ledger
from edv.governance.supervisor import NotAuthorised, PolicyChanged, Supervisor
from edv.reports import evidence

pytestmark = pytest.mark.governance

MATCH_FACTS = {"confidence": 0.98, "dob_conflict": False, "ssn_last4_conflict": False, "cluster_size": 2}
PUBLISH_FACTS = {"env": "dev", "reconciled": True, "dq_critical_passed": True, "lineage_complete": True}


@pytest.fixture
def sup(scratch):
    w, c = scratch
    return Supervisor(w, c)


@pytest.mark.req("GOV-01")
@pytest.mark.parametrize("actor, action, facts, outcome", [
    ("match-agent", "AUTO_MERGE", MATCH_FACTS, "APPROVED"),
    ("match-agent", "AUTO_MERGE", dict(MATCH_FACTS, confidence=0.85), "ESCALATED"),
    ("match-agent", "AUTO_MERGE", dict(MATCH_FACTS, dob_conflict=True), "ESCALATED"),
    ("match-agent", "AUTO_MERGE", dict(MATCH_FACTS, cluster_size=9), "ESCALATED"),
    ("match-agent", "PUBLISH_GOLD", PUBLISH_FACTS, "DENIED"),
    ("publish-agent", "PUBLISH_GOLD", PUBLISH_FACTS, "APPROVED"),
    ("publish-agent", "PUBLISH_GOLD", dict(PUBLISH_FACTS, env="prod"), "ESCALATED"),
    ("publish-agent", "PUBLISH_GOLD", dict(PUBLISH_FACTS, reconciled=False), "DENIED"),
    ("publish-agent", "PUBLISH_GOLD", {k: v for k, v in PUBLISH_FACTS.items() if k != "lineage_complete"}, "DENIED"),
    ("report-agent", "PUBLISH_REPORT", {"grounded": False}, "DENIED"),
    ("report-agent", "PUBLISH_REPORT", {"grounded": True}, "APPROVED"),
    ("deploy-agent", "DEPLOY_SCHEMA", {"env": "dev", "checksums_valid": True, "in_order": True}, "APPROVED"),
    ("ana.steward", "MATCH_DECISION", {}, "APPROVED"),
    ("ana.steward", "APPROVE_OVERRIDE", {}, "DENIED"),
    ("dana.release", "MATCH_DECISION", {}, "DENIED"),
    ("mallory", "MATCH_DECISION", {}, "DENIED"),
])
def test_each_decision_follows_the_authority_policy(sup, actor, action, facts, outcome):
    d = sup.decide(actor, action, "subject-1", facts)
    assert d.outcome == outcome, d.reasons
    assert d.reasons


@pytest.mark.req("GOV-01")
def test_escalations_name_the_role_that_must_approve(sup):
    d = sup.decide("publish-agent", "PUBLISH_GOLD", "gold@batch2", dict(PUBLISH_FACTS, env="prod"))
    assert d.escalate_to == "release_manager"
    with pytest.raises(NotAuthorised):
        sup.approve_escalation(d, "carla.lead")
    ok = sup.approve_escalation(d, "dana.release")
    assert ok.outcome == "APPROVED" and "approved by dana.release (release_manager)" in ok.reasons
    with pytest.raises(ValueError):
        sup.approve_escalation(ok, "dana.release")


@pytest.mark.req("GOV-01", "GOV-02")
def test_every_automated_merge_went_through_the_supervisor(con):
    merges = con.execute("SELECT count(*) FROM mdm.xref WHERE active AND assigned_by = 'match-agent'").fetchall()[0][0]
    decided = con.execute("SELECT count(*) FROM governance.decision WHERE actor = 'match-agent' AND "
                          "action = 'AUTO_MERGE'").fetchall()[0][0]
    assert merges > 0 and decided > 0
    unapproved = con.execute("""SELECT count(*) FROM mdm.xref x WHERE active AND assigned_by = 'match-agent'
        AND NOT EXISTS (SELECT 1 FROM governance.decision d WHERE d.actor = 'match-agent'
                        AND d.outcome = 'APPROVED' AND d.subject LIKE '%' || x.source || ':' || x.source_key || '%')
        """).fetchall()[0][0]
    assert unapproved == 0


@pytest.mark.req("GOV-01")
def test_policy_is_locked_for_the_supervisors_lifetime(sup, monkeypatch):
    monkeypatch.setattr(supmod, "policy_sha256", lambda: "0" * 64)
    with pytest.raises(PolicyChanged):
        sup.decide("publish-agent", "PUBLISH_GOLD", "x", PUBLISH_FACTS)


@pytest.mark.req("GOV-02", "GOV-03")
def test_receipts_record_the_policy_they_were_decided_under(ws):
    recs = [json.loads(line) for line in (ws.evidence / "receipts.jsonl").read_text().splitlines()]
    assert {r["policy_sha256"] for r in recs} == {supmod.policy_sha256()}


@pytest.mark.req("GOV-03")
def test_the_ledger_verifies(ws):
    res = verify_ledger(ws.evidence / "receipts.jsonl", (ws.evidence / "keys" / "signing.pub").read_bytes(),
                        {supmod.policy_sha256()})
    assert res["ok"] and res["count"] > 0, res["errors"]


@pytest.mark.req("GOV-02")
def test_every_decision_is_covered_by_a_receipt(ws, con):
    g = evidence.governance(ws, con)
    assert g["problems"] == 0, g
    recs = {r["receipt_id"]: r for r in map(json.loads, (ws.evidence / "receipts.jsonl").read_text().splitlines())}
    for rid, n in con.execute("SELECT receipt_id, count(*) FROM governance.decision GROUP BY 1").fetchall():
        assert recs[rid]["decision_count"] == n, rid


def _tamper(ws, tmp_path, fn):
    path = tmp_path / "receipts.jsonl"
    lines = (ws.evidence / "receipts.jsonl").read_text().splitlines()
    path.write_text("\n".join(fn(lines)) + "\n")
    return verify_ledger(path, (ws.evidence / "keys" / "signing.pub").read_bytes())


def _edit_outcome(lines):
    r = json.loads(lines[1])
    r["outcome"] = "APPROVED" if r["outcome"] != "APPROVED" else "DENIED"
    return [lines[0], json.dumps(r, sort_keys=True), *lines[2:]]


def _edit_and_rehash(lines):
    from edv.governance.receipts import canonical_bytes, sha256

    r = json.loads(lines[1])
    r["actor"] = "someone-else"
    r.pop("hash")
    r["hash"] = sha256(canonical_bytes(r))
    return [lines[0], json.dumps(r, sort_keys=True), *lines[2:]]


@pytest.mark.security
@pytest.mark.req("GOV-04")
@pytest.mark.parametrize("name, fn, expect", [
    ("edited", _edit_outcome, "hash mismatch"),
    ("edited and re-hashed", _edit_and_rehash, "signature invalid"),
    ("deleted", lambda ls: [ls[0], *ls[2:]], "out of sequence"),
    ("reordered", lambda ls: [ls[1], ls[0], *ls[2:]], "chain broken"),
    ("truncated head", lambda ls: ls[1:], "out of sequence"),
])
def test_ledger_tampering_is_detected(ws, tmp_path, name, fn, expect):
    res = _tamper(ws, tmp_path, fn)
    assert not res["ok"]
    assert any(expect in e for e in res["errors"]), res["errors"]


@pytest.mark.security
@pytest.mark.req("GOV-03")
def test_a_different_key_cannot_vouch_for_the_ledger(ws, tmp_path):
    other = KeyStore(tmp_path / "keys")
    res = verify_ledger(ws.evidence / "receipts.jsonl", other.public_pem)
    assert not res["ok"] and all("signature invalid" in e for e in res["errors"])


@pytest.mark.security
@pytest.mark.req("GOV-03")
def test_receipts_from_an_unknown_policy_are_flagged(ws):
    res = verify_ledger(ws.evidence / "receipts.jsonl", (ws.evidence / "keys" / "signing.pub").read_bytes(),
                        {"f" * 64})
    assert not res["ok"] and "unknown policy" in res["errors"][0]


@pytest.mark.req("GOV-03")
def test_signing_key_is_private_to_the_workspace(ws):
    key = ws.evidence / "keys" / "signing.key"
    assert oct(key.stat().st_mode & 0o777) == "0o600"


@pytest.mark.req("GOV-03")
def test_a_new_supervisor_continues_the_same_chain(scratch):
    w, c = scratch
    before = len((w.evidence / "receipts.jsonl").read_text().splitlines())
    s = Supervisor(w, c)
    s.record([s.decide("report-agent", "PUBLISH_REPORT", "r", {"grounded": True})], kind="PUBLICATION")
    res = verify_ledger(w.evidence / "receipts.jsonl", (w.evidence / "keys" / "signing.pub").read_bytes())
    assert res["ok"] and res["count"] == before + 1
    shutil.rmtree(w.evidence / "keys")  # losing the key means new receipts would not verify against the old one
    s2 = Supervisor(w, c)
    s2.record([s2.decide("report-agent", "PUBLISH_REPORT", "r", {"grounded": True})], kind="PUBLICATION")
    old_pub = res  # noqa: F841 - documented behaviour: a regenerated key breaks verification
    assert not verify_ledger(w.evidence / "receipts.jsonl",
                             (w.evidence / "keys" / "signing.pub").read_bytes())["ok"]
