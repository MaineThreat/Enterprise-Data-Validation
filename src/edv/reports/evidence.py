"""Collect evidence from the workspace and evaluate the release gates."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from edv import defects
from edv.governance.receipts import verify_ledger
from edv.pipeline.warehouse import CONFIG_DIR, Workspace, load_config, rows, sha256_file
from edv.semantic.powerbi import LocalEngine
from edv.validate import bi, dq, lineage, mdm_eval, recon, sttm

REQUIREMENTS = Path(__file__).resolve().parents[3] / "requirements" / "requirements.yaml"


def _load(path: Path):
    return json.loads(path.read_text()) if path.exists() else None


def governance(ws: Workspace, con) -> dict:
    ledger = ws.evidence / "receipts.jsonl"
    v = verify_ledger(ledger, (ws.evidence / "keys" / "signing.pub").read_bytes()) if ledger.exists() else \
        {"ok": False, "count": 0, "errors": ["no ledger"]}
    outcomes = Counter(r[0] for r in con.execute("SELECT outcome FROM governance.decision").fetchall())
    ids = {json.loads(line)["receipt_id"] for line in ledger.read_text().splitlines()} if ledger.exists() else set()
    referenced = {r[0] for r in con.execute("SELECT DISTINCT receipt_id FROM governance.decision").fetchall()}
    missing = con.execute("SELECT count(*) FROM governance.decision WHERE receipt_id IS NULL").fetchall()[0][0]
    by_actor = {f"{a} {act}": n for a, act, n in con.execute(
        "SELECT actor, action, count(*) FROM governance.decision GROUP BY 1, 2 ORDER BY 3 DESC").fetchall()}
    problems = len(v["errors"]) + missing + len(referenced - ids)
    return {"decisions": sum(outcomes.values()), "approved": outcomes.get("APPROVED", 0),
            "escalated": outcomes.get("ESCALATED", 0), "denied": outcomes.get("DENIED", 0), "receipts": v["count"],
            "ledger_verified": v["ok"], "ledger_errors": v["errors"][:5], "decisions_without_receipt": missing,
            "receipts_referenced_but_missing": len(referenced - ids), "by_actor_action": by_actor,
            "problems": problems}


def collect(ws: Workspace, truth: dict | None = None) -> dict:
    con = ws.connect()
    try:
        return _collect(ws, con, truth)
    finally:
        con.close()


def _collect(ws, con, truth) -> dict:
    latest = con.execute("SELECT max(batch_id) FROM audit.run WHERE status = 'SUCCEEDED'").fetchall()[0][0]
    rc = recon.reconcile(con, ws.landing)
    dq_results = dq.run_rules(con)
    dqs = dq.summary(dq_results)
    sc, so = sttm.validate_customers(con), sttm.validate_orders(con)
    sttm_mism = sum(c["mismatches"] for c in sc["per_column"].values()) + sum(
        so["summary"]["mismatched_columns"].values()) + sc["summary"]["missing_in_right"] + \
        sc["summary"]["extra_in_right"] + so["summary"]["missing_in_right"] + so["summary"]["extra_in_right"]
    truth_totals = truth["totals"][f"through_batch_{latest}"] if truth else None
    bres = bi.validate(LocalEngine(con), con, ws.landing, truth_totals)
    cw = mdm_eval.crosswalk(con)
    surv = mdm_eval.survivorship(con)
    lin = lineage.check(con)
    gov = governance(ws, con)
    open_tasks = con.execute("SELECT count(*) FROM stewardship.task WHERE status = 'OPEN'").fetchall()[0][0]
    ev: dict = {
        "batch": latest,
        "runs": rows(con, "SELECT run_id, batch_id, mode, status, started_at, finished_at, resumed_from FROM audit.run "
                          "ORDER BY started_at"),
        "load_log": rows(con, "SELECT batch_id, source, file, file_sha256, rows_in, rows_loaded, rows_rejected FROM "
                              "audit.load_log ORDER BY ts"),
        "reconciliation": {"checks": len(rc["checks"]), "passed": sum(c["ok"] for c in rc["checks"]),
                           "detail": rc["checks"], "record_level_orders": rc["record_level_orders"],
                           "gold_by_status": rc["gold_by_status"], **rc["control_totals"]},
        "sttm": {"customers": sc, "orders": so, "mismatches": sttm_mism},
        "data_quality": {**dqs, "results": [r.as_dict() for r in dq_results]},
        "bi": {"checks": len(bres["checks"]), "passed": sum(c["ok"] for c in bres["checks"]),
               "detail": bres["checks"], "net_revenue": bres["totals"]["[Net Revenue]"], "engine": bres["engine"],
               "totals": bres["totals"]},
        "crosswalk": cw, "survivorship": surv, "lineage": lin, "governance": gov,
        "stewardship": {"open_tasks": open_tasks, "decided": con.execute(
            "SELECT count(*) FROM stewardship.task WHERE status = 'DECIDED'").fetchall()[0][0],
                        "change_requests": rows(con, "SELECT kind, status, count(*) AS n FROM stewardship.change_request "
                                                     "GROUP BY 1, 2 ORDER BY 1, 2")},
        "band_consistency": mdm_eval.band_consistency(con),
        "active_defects": defects.any_active(),
    }
    if truth:
        mq = mdm_eval.match_quality(con, truth["record_entity"])
        ev["mdm"] = {"source_records": cw["silver_records"], "golden_records": mq["golden_records"],
                     "true_people": mq["true_people"], "precision": mq["pairwise"]["precision"],
                     "recall": mq["pairwise"]["recall"], "f1": mq["pairwise"]["f1"], "open_tasks": open_tasks,
                     "split_people": mq["split_people"], "overmerged_golden_records": mq["overmerged_golden_records"],
                     "pairwise": mq["pairwise"],
                     "calibration": mdm_eval.confidence_calibration(con, truth["record_entity"]),
                     "truth_accuracy": mdm_eval.truth_accuracy(con, truth)}
        ev["bi"]["active_customers_vs_true_people"] = {
            "reported": bres["totals"]["[Active Customers]"], "true": truth_totals["active_customers"]}
    out = ws.out
    ev["security"] = _load(out / "security.json")
    ev["tests"] = _load(out / "test_results.json")
    ev["defect_matrix"] = _load(out / "defect_matrix.json")
    ev["readiness"] = readiness(ev)
    return ev


def requirement_coverage(tests: dict | None) -> dict:
    reqs = load_yaml(REQUIREMENTS)["requirements"]
    results = (tests or {}).get("tests", [])
    cov = {}
    for r in reqs:
        linked = [t for t in results if r["id"] in t.get("reqs", [])]
        cov[r["id"]] = {"text": r["text"], "area": r["area"], "tests": len(linked),
                        "passed": sum(t["outcome"] == "passed" for t in linked),
                        "failed": sum(t["outcome"] == "failed" for t in linked)}
    return cov


def load_yaml(path: Path):
    import yaml

    return yaml.safe_load(path.read_text())


def readiness(ev: dict) -> dict:
    sec = ev.get("security")
    tests = ev.get("tests")
    dm = ev.get("defect_matrix")
    cov = requirement_coverage(tests)
    metrics = {
        "reconciliation_failed": ev["reconciliation"]["checks"] - ev["reconciliation"]["passed"],
        "sttm_mismatches": ev["sttm"]["mismatches"],
        "dq_critical_failed": len(ev["data_quality"]["critical_failed"]),
        "match_precision": ev.get("mdm", {}).get("precision"),
        "match_recall": ev.get("mdm", {}).get("recall"),
        "open_tasks": ev["stewardship"]["open_tasks"],
        "survivorship_mismatches": sum(ev["survivorship"]["mismatches"].values()),
        "crosswalk_problems": 0 if ev["crosswalk"]["ok"] else 1,
        "bi_failed": ev["bi"]["checks"] - ev["bi"]["passed"],
        "lineage_problems": 0 if ev["lineage"]["ok"] else 1,
        "governance_problems": ev["governance"]["problems"],
        "security_failed": (sec["checks"] - sec["passed"]) if sec else None,
        "test_problems": (tests["summary"]["failed"] + tests["summary"]["errors"]
                          + sum(1 for c in cov.values() if c["passed"] == 0)) if tests else None,
        "defects_missed": len(dm["missed"]) if dm else None,
    }
    gates = []
    for g in load_config("readiness.yaml")["gates"]:
        v = metrics[g["metric"]]
        if v is None:
            passed, shown = False, "not run"
        elif "max" in g:
            passed, shown = v <= g["max"], v
        else:
            passed, shown = v >= g["min"], v
        gates.append({"id": g["id"], "name": g["name"], "value": shown, "passed": passed,
                      "threshold": (f"<= {g['max']}" if "max" in g else f">= {g['min']}")})
    blocked = bool(ev["active_defects"])
    passed = sum(g["passed"] for g in gates)
    return {"verdict": "READY" if passed == len(gates) and not blocked else "NOT READY", "passed": passed,
            "total": len(gates), "gates": gates, "gates_sha256": sha256_file(CONFIG_DIR / "readiness.yaml"),
            "blocked_by_seeded_defect": blocked, "requirement_coverage": cov}
