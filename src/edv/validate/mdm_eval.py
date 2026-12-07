"""MDM validation: match quality against ground truth, confidence calibration, crosswalk integrity, survivorship.

The survivorship oracle below implements docs/survivorship.md from scratch (it does not import the pipeline's
``survive``). Match quality uses the generator's hidden record-to-person truth.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from itertools import combinations

from edv.pipeline.warehouse import load_config, rows

TRUST = ["crm", "erp", "ecom"]


def _pairs(assign: dict[str, str]) -> set[tuple[str, str]]:
    groups = defaultdict(list)
    for rec, g in assign.items():
        groups[g].append(rec)
    return {p for members in groups.values() for p in combinations(sorted(members), 2)}


def match_quality(con, truth_record_entity: dict[str, str]) -> dict:
    pred = dict(con.execute("SELECT source || ':' || source_key, golden_id FROM mdm.xref WHERE active").fetchall())
    truth = {r: truth_record_entity[r] for r in pred}
    P, T = _pairs(pred), _pairs(truth)
    tp = len(P & T)
    precision = tp / len(P) if P else 1.0
    recall = tp / len(T) if T else 1.0
    # entity-level: true people split across golden records, golden records mixing people
    golden_people = defaultdict(set)
    person_golden = defaultdict(set)
    for r, g in pred.items():
        golden_people[g].add(truth[r])
        person_golden[truth[r]].add(g)
    return {
        "pairwise": {"predicted": len(P), "true": len(T), "true_positive": tp, "false_positive": len(P - T),
                     "false_negative": len(T - P), "precision": round(precision, 4), "recall": round(recall, 4),
                     "f1": round(2 * precision * recall / (precision + recall), 4) if precision + recall else 0.0},
        "golden_records": len(golden_people), "true_people": len(person_golden),
        "overmerged_golden_records": sum(1 for v in golden_people.values() if len(v) > 1),
        "split_people": sum(1 for v in person_golden.values() if len(v) > 1),
        "false_positive_examples": sorted(P - T)[:5], "false_negative_examples": sorted(T - P)[:5],
    }


def confidence_calibration(con, truth_record_entity: dict[str, str]) -> dict:
    """Per band: how often a scored pair is truly the same person. AUTO must be ~1.0; NO_MATCH must be ~0."""
    out = {}
    for band, n, same in _band_rows(con, truth_record_entity):
        out[band] = {"pairs": n, "truly_same": same, "precision": round(same / n, 4) if n else None}
    return out


def _band_rows(con, truth):
    agg: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for a, b, band in con.execute("SELECT rec_a, rec_b, band FROM mdm.match_pair").fetchall():
        agg[band][0] += 1
        agg[band][1] += int(truth.get(a) == truth.get(b))
    return [(k, v[0], v[1]) for k, v in sorted(agg.items())]


def band_consistency(con) -> dict:
    """Bands must follow the thresholds in config/mdm.yaml exactly."""
    t = load_config("mdm.yaml")["match"]["thresholds"]
    bad = con.execute(
        "SELECT count(*) FROM mdm.match_pair WHERE band <> CASE WHEN confidence >= ? THEN 'AUTO' "
        "WHEN confidence >= ? THEN 'REVIEW' ELSE 'NO_MATCH' END", [t["auto_merge"], t["review"]]).fetchall()[0][0]
    return {"thresholds": t, "inconsistent_pairs": bad, "ok": bad == 0}


def crosswalk(con) -> dict:
    silver = con.execute("SELECT count(*) FROM silver.customer").fetchall()[0][0]
    active = con.execute("SELECT count(*) FROM mdm.xref WHERE active").fetchall()[0][0]
    multi = con.execute("SELECT count(*) FROM (SELECT source, source_key FROM mdm.xref WHERE active GROUP BY 1, 2 "
                        "HAVING count(*) > 1)").fetchall()[0][0]
    orphan_links = con.execute("SELECT count(*) FROM mdm.xref x WHERE active AND NOT EXISTS (SELECT 1 FROM "
                               "silver.customer s WHERE s.source = x.source AND s.source_key = x.source_key)"
                               ).fetchall()[0][0]
    dangling = con.execute("SELECT count(*) FROM mdm.xref WHERE active AND golden_id NOT IN "
                           "(SELECT golden_id FROM mdm.golden WHERE is_current)").fetchall()[0][0]
    member_mismatch = con.execute(
        "SELECT count(*) FROM mdm.golden g WHERE is_current AND member_count <> "
        "(SELECT count(*) FROM mdm.xref x WHERE x.active AND x.golden_id = g.golden_id)").fetchall()[0][0]
    return {"silver_records": silver, "active_links": active, "records_with_multiple_links": multi,
            "links_without_source_record": orphan_links, "links_to_missing_golden": dangling,
            "member_count_mismatches": member_mismatch,
            "ok": silver == active and multi == orphan_links == dangling == member_mismatch == 0}


# ---------------------------------------------------------------- survivorship oracle
def expected_golden(con) -> dict[str, dict]:
    members = defaultdict(list)
    for r in rows(con, "SELECT s.*, x.golden_id FROM silver.customer s JOIN mdm.xref x ON x.active AND "
                       "x.source = s.source AND x.source_key = s.source_key"):
        members[r["golden_id"]].append(r)
    overrides = {(g, a): v for g, a, v in con.execute(
        "SELECT golden_id, attribute, value FROM stewardship.override WHERE active").fetchall()}
    out = {}
    for gid, ms in members.items():
        exp = {}

        def newest(seq):
            return sorted(seq, key=lambda rec: rec["updated_at"] or datetime.min, reverse=True)

        def trusted(seq):
            return sorted(newest(seq), key=lambda rec: TRUST.index(rec["source"]))

        for attr in ("first_name", "last_name", "ssn_last4"):
            exp[attr] = next((m[attr] for m in trusted(ms) if m[attr]), None)
        dobs = Counter(m["dob"] for m in ms if m["dob"])
        if dobs:
            top = max(dobs.values())
            exp["dob"] = next(m["dob"] for m in trusted(ms) if m["dob"] and dobs[m["dob"]] == top)
        else:
            exp["dob"] = None
        exp["email"] = next((m["email"] for m in newest(ms) if m["email"]), None)
        exp["phone"] = next((m["phone"] for m in newest(ms) if m["phone"]), None)
        with_addr = [m for m in newest(ms) if m["address_line"]]
        erp = [m for m in with_addr if m["source"] == "erp"]
        src = (erp or with_addr or [None])[0]
        for a in ("address_line", "city", "state", "postal_code"):
            exp[a] = src[a] if src else None
        for (g, a), v in overrides.items():
            if g == gid:
                exp[a] = v
        out[gid] = exp
    return out


def survivorship(con) -> dict:
    expected = expected_golden(con)
    actual = {r["golden_id"]: r for r in rows(con, "SELECT * FROM mdm.golden WHERE is_current")}
    mism = defaultdict(list)
    for gid, exp in expected.items():
        act = actual.get(gid)
        if act is None:
            mism["missing_golden"].append(gid)
            continue
        for attr, v in exp.items():
            a = act[attr]
            if (str(a) if a is not None else None) != (str(v) if v is not None else None):
                mism[attr].append({"golden_id": gid, "expected": str(v), "actual": str(a)})
    prov_ok = 0
    for act in actual.values():
        prov = json.loads(act["provenance"])
        prov_ok += int(all(k in prov for k in ("first_name", "email", "address_line")))
    return {"golden_checked": len(expected), "mismatches": {k: len(v) for k, v in mism.items()},
            "examples": {k: v[:3] for k, v in mism.items()}, "provenance_complete": prov_ok == len(actual),
            "ok": not mism}


def truth_accuracy(con, truth: dict) -> dict:
    """Informational: how often golden attributes equal the person's true current attributes (CRM/ERP-backed only)."""
    ents = truth["entities"]
    rec_ent = truth["record_entity"]
    by_golden = defaultdict(set)
    sources = defaultdict(set)
    for rec, gid in con.execute("SELECT source || ':' || source_key, golden_id FROM mdm.xref WHERE active").fetchall():
        by_golden[gid].add(rec_ent[rec])
        sources[gid].add(rec.split(":")[0])
    checked = correct = 0
    for g in rows(con, "SELECT golden_id, first_name, last_name, state FROM mdm.golden WHERE is_current"):
        people = by_golden[g["golden_id"]]
        if len(people) != 1 or not ({"crm", "erp"} & sources[g["golden_id"]]):
            continue
        e = ents[next(iter(people))]
        checked += 1
        correct += int(g["first_name"] == e["first_name"] and g["last_name"] == e["last_name"]
                       and g["state"] == e["state"])
    return {"golden_checked": checked, "name_and_state_correct": correct,
            "rate": round(correct / checked, 4) if checked else None}
