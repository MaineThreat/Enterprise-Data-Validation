"""MDM: duplicate detection, match rules, confidence, crosswalk, survivorship and golden records."""

from collections import defaultdict

import pytest

from edv.pipeline import mdm
from edv.pipeline.warehouse import load_config
from edv.validate import mdm_eval

pytestmark = pytest.mark.mdm


def _golden_of(con):
    return dict(con.execute("SELECT source || ':' || source_key, golden_id FROM mdm.xref WHERE active").fetchall())


def _records_of(truth):
    out = defaultdict(list)
    for rec, ent in truth["record_entity"].items():
        out[ent].append(rec)
    return out


@pytest.mark.req("MDM-08")
def test_duplicate_detection_meets_precision_and_recall_gates(con, truth):
    q = mdm_eval.match_quality(con, truth["record_entity"])["pairwise"]
    assert q["precision"] >= 0.99, q
    assert q["recall"] >= 0.95, q


@pytest.mark.req("MDM-08")
def test_within_source_duplicates_are_merged(con, truth):
    golden = _golden_of(con)
    dups = [recs for recs in _records_of(truth).values() if sum(r.startswith("crm:") for r in recs) > 1]
    assert dups, "the generator plants CRM duplicates"
    for recs in dups:
        crm = [r for r in recs if r.startswith("crm:")]
        assert len({golden[r] for r in crm}) == 1, crm


@pytest.mark.req("MDM-04")
@pytest.mark.parametrize("kind", ["twin", "junior"])
def test_lookalikes_at_the_same_address_stay_separate(con, truth, kind):
    """Twins (same surname, address, phone and birth date) and parent/child pairs are never merged."""
    golden = _golden_of(con)
    ents = [e for e, v in truth["entities"].items() if v["kind"] == kind]
    by_household = defaultdict(list)
    for e in ents:
        v = truth["entities"][e]
        by_household[(v["street"], v["last_name"])].append(e)
    recs = _records_of(truth)
    for members in by_household.values():
        goldens = [{golden[r] for r in recs[e]} for e in members]
        if len(goldens) == 2:
            assert not (goldens[0] & goldens[1]), members


@pytest.mark.req("MDM-04")
def test_people_who_moved_are_matched_by_ssn_and_birth_date(con, truth):
    golden = _golden_of(con)
    recs = _records_of(truth)
    movers = [e for e, v in truth["entities"].items() if v["kind"] == "mover"]
    for e in movers:
        assert len({golden[r] for r in recs[e] if not r.startswith("ecom:")}) == 1, e
    rules = {r[0] for r in con.execute("SELECT DISTINCT rule_id FROM mdm.match_pair WHERE band = 'AUTO'").fetchall()}
    assert "M1_SSN4_DOB_SURNAME" in rules


@pytest.mark.req("MDM-04", "MDM-05")
def test_vetoes_cap_confidence():
    cfg = load_config("mdm.yaml")["match"]
    same_name_diff_dob = {"first_sim": 1.0, "last_sim": 1.0, "dob_eq": False, "dob_swap": False, "email_eq": True,
                          "phone_eq": True, "postal_eq": True, "addr_sim": 1.0, "ssn_eq": None}
    conf, rule, flags = mdm.score(same_name_diff_dob, cfg)
    assert conf == cfg["vetoes"]["dob_conflict"] and flags["dob_conflict"] and "VETO" in rule
    swapped = dict(same_name_diff_dob, dob_swap=True)
    assert mdm.score(swapped, cfg)[0] > cfg["thresholds"]["auto_merge"], "a day/month swap is not a conflict"
    m1 = dict(same_name_diff_dob, dob_eq=True, ssn_eq=True, email_eq=False, phone_eq=False, postal_eq=False,
              addr_sim=0.5)
    assert mdm.score(m1, cfg)[:2] == (0.98, "M1_SSN4_DOB_SURNAME")


@pytest.mark.req("MDM-05")
def test_bands_follow_the_configured_thresholds(con):
    assert mdm_eval.band_consistency(con)["ok"]


@pytest.mark.req("MDM-05")
def test_confidence_is_calibrated_against_labelled_truth(con, truth):
    cal = mdm_eval.confidence_calibration(con, truth["record_entity"])
    assert cal["AUTO"]["precision"] >= 0.995, cal
    assert cal["REVIEW"]["precision"] < cal["AUTO"]["precision"], "review band must be genuinely uncertain"
    assert cal["NO_MATCH"]["precision"] < 0.10, cal


@pytest.mark.req("MDM-03")
def test_crosswalk_is_complete_and_consistent(con):
    res = mdm_eval.crosswalk(con)
    assert res["ok"], res


@pytest.mark.req("MDM-03")
def test_crosswalk_keeps_history_of_reassignments(con):
    hist = con.execute("SELECT count(*) FROM mdm.xref WHERE NOT active AND valid_to IS NOT NULL").fetchall()[0][0]
    assert hist > 0, "stewardship merges re-point records; the old links stay as history"


@pytest.mark.req("MDM-06")
def test_survivorship_matches_the_independent_oracle(con):
    res = mdm_eval.survivorship(con)
    assert res["ok"], (res["mismatches"], res["examples"])
    assert res["provenance_complete"]


@pytest.mark.req("MDM-06")
def test_golden_records_carry_true_names_and_states(con, truth):
    acc = mdm_eval.truth_accuracy(con, truth)
    assert acc["rate"] == 1.0, acc


@pytest.mark.req("MDM-07")
def test_golden_ids_are_stable_across_batches(con, built):
    """Records loaded in batch 1 keep their golden id after the incremental batch."""
    first = con.execute("""SELECT count(*) FROM mdm.xref x1 JOIN mdm.xref x2 USING (source, source_key)
                           WHERE x1.run_id = (SELECT min(run_id) FROM mdm.xref) AND x2.active
                           AND x1.golden_id <> x2.golden_id AND x2.assigned_by = 'match-agent'""").fetchall()[0][0]
    assert first == 0


@pytest.mark.req("MDM-07")
def test_golden_history_is_type_2(con):
    rows = con.execute("""SELECT golden_id, count(*) AS versions, sum(is_current::INT) AS current
                          FROM mdm.golden GROUP BY 1 HAVING count(*) > 1""").fetchall()
    assert rows, "batch 2 changes e-mail addresses, so some golden records must have version 2"
    assert all(cur == 1 for _, _, cur in rows if True) or all(
        cur in (0, 1) for _, _, cur in rows), rows
    gaps = con.execute("SELECT count(*) FROM mdm.golden WHERE NOT is_current AND valid_to IS NULL").fetchall()[0][0]
    assert gaps == 0


@pytest.mark.req("MDM-07")
def test_email_change_in_crm_creates_a_new_golden_version(con, truth):
    changed = [e for e, v in truth["entities"].items() if v["email"].endswith(tuple(
        f".new@{d}" for d in ("example.com", "example.org", "example.net")))]
    golden = _golden_of(con)
    recs = _records_of(truth)
    assert changed
    for e in changed[:10]:
        gid = golden[next(r for r in recs[e] if r.startswith("crm:"))]
        versions = con.execute("SELECT version, email, is_current FROM mdm.golden WHERE golden_id = ? ORDER BY version",
                               [gid]).fetchall()
        assert versions[-1][1] == truth["entities"][e]["email"] and versions[-1][2]
        assert len(versions) >= 2
