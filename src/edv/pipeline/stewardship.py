"""Stewardship workflows: exception queue, match decisions, overrides and unmerges with maker-checker approval.

Every human action is checked by the supervisor against the user's role and covered by a signed receipt.
Overrides and unmerges take effect on the next MDM run and stay in effect on every run after it.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from edv import defects
from edv.governance.supervisor import NotAuthorised, Supervisor
from edv.pipeline.mdm import ATTRS
from edv.pipeline.warehouse import canonical, rows


class MakerCheckerViolation(PermissionError):
    pass


def open_tasks(con) -> list[dict]:
    return rows(con, "SELECT * FROM stewardship.task WHERE status = 'OPEN' ORDER BY confidence DESC, task_id")


def _authorise(sup: Supervisor, user: str, action: str, subject: str, facts: dict) -> str:
    d = sup.decide(user, action, subject, facts)
    receipt = sup.record([d], kind="HUMAN_DECISION", actor=user)
    if d.outcome != "APPROVED":
        raise NotAuthorised("; ".join(d.reasons))
    return receipt["receipt_id"]


def decide_match(con, sup: Supervisor, task_id: str, user: str, decision: str) -> str:
    if decision not in ("MERGE", "NO_MERGE"):
        raise ValueError("decision must be MERGE or NO_MERGE")
    task = rows(con, "SELECT * FROM stewardship.task WHERE task_id = ?", [task_id])
    if not task or task[0]["status"] != "OPEN":
        raise ValueError(f"task {task_id} is not open")
    t = task[0]
    rid = _authorise(sup, user, "MATCH_DECISION", f"{t['rec_a']}|{t['rec_b']}",
                     {"task_id": task_id, "decision": decision, "confidence": t["confidence"]})
    now = datetime.now()
    con.execute("INSERT INTO stewardship.match_decision VALUES (?,?,?,?,?,?)",
                [t["rec_a"], t["rec_b"], decision, user, rid, now])
    con.execute("UPDATE stewardship.task SET status = 'DECIDED', decided_by = ?, decision = ?, decided_at = ?, "
                "receipt_id = ? WHERE task_id = ?", [user, decision, now, rid, task_id])
    _history(con, user, "STEWARD_DECISION", None, f"{t['rec_a']}|{t['rec_b']}", {"decision": decision}, rid)
    return rid


def request_override(con, sup: Supervisor, user: str, golden_id: str, attribute: str, value: str, reason: str) -> str:
    if attribute not in ATTRS:
        raise ValueError(f"unknown attribute {attribute}")
    if not reason.strip():
        raise ValueError("an override needs a reason")
    rid = _authorise(sup, user, "REQUEST_OVERRIDE", golden_id, {"attribute": attribute})
    req = f"CR-{uuid.uuid4().hex[:10]}"
    con.execute("INSERT INTO stewardship.change_request VALUES (?,?,?,?,?,?,?,?,'PENDING',NULL,?,?,NULL)",
                [req, "OVERRIDE", None, golden_id, attribute, value, reason, user, rid, datetime.now()])
    return req


def request_unmerge(con, sup: Supervisor, user: str, record_key: str, reason: str) -> str:
    gid = con.execute("SELECT golden_id FROM mdm.xref WHERE source || ':' || source_key = ? AND active",
                      [record_key]).fetchone()
    if not gid:
        raise ValueError(f"{record_key} is not linked to a golden record")
    rid = _authorise(sup, user, "REQUEST_UNMERGE", record_key, {"golden_id": gid[0]})
    req = f"CR-{uuid.uuid4().hex[:10]}"
    con.execute("INSERT INTO stewardship.change_request VALUES (?,?,?,?,NULL,NULL,?,?,'PENDING',NULL,?,?,NULL)",
                [req, "UNMERGE", record_key, gid[0], reason, user, rid, datetime.now()])
    return req


def approve(con, sup: Supervisor, request_id: str, approver: str) -> str:
    req = rows(con, "SELECT * FROM stewardship.change_request WHERE request_id = ?", [request_id])
    if not req or req[0]["status"] != "PENDING":
        raise ValueError(f"request {request_id} is not pending")
    r = req[0]
    if approver == r["requested_by"]:
        raise MakerCheckerViolation("the approver must be a different person from the requester")
    rid = _authorise(sup, approver, f"APPROVE_{r['kind']}", request_id,
                     {"requested_by": r["requested_by"], "kind": r["kind"]})
    now = datetime.now()
    con.execute("UPDATE stewardship.change_request SET status = 'APPROVED', approved_by = ?, decided_at = ? "
                "WHERE request_id = ?", [approver, now, request_id])
    if r["kind"] == "OVERRIDE":
        con.execute("UPDATE stewardship.override SET active = FALSE WHERE golden_id = ? AND attribute = ?",
                    [r["golden_id"], r["attribute"]])
        con.execute("INSERT INTO stewardship.override VALUES (?,?,?,?,TRUE,?)",
                    [r["golden_id"], r["attribute"], r["value"], request_id, now])
        _history(con, approver, "OVERRIDE", r["golden_id"], None,
                 {"attribute": r["attribute"], "value": r["value"], "request_id": request_id,
                  "requested_by": r["requested_by"]}, rid)
    else:
        con.execute("INSERT INTO stewardship.unmerge VALUES (?,?,?)", [r["record_key"], request_id, now])
        if not defects.active("unmerge-no-audit"):
            _history(con, approver, "UNMERGE", r["golden_id"], r["record_key"],
                     {"request_id": request_id, "requested_by": r["requested_by"], "reason": r["reason"]}, rid)
    return rid


def reject(con, sup: Supervisor, request_id: str, approver: str, reason: str) -> None:
    req = rows(con, "SELECT * FROM stewardship.change_request WHERE request_id = ?", [request_id])
    if not req or req[0]["status"] != "PENDING":
        raise ValueError(f"request {request_id} is not pending")
    rid = _authorise(sup, approver, f"APPROVE_{req[0]['kind']}", request_id, {"rejected": True, "reason": reason})
    con.execute("UPDATE stewardship.change_request SET status = 'REJECTED', approved_by = ?, decided_at = ? "
                "WHERE request_id = ?", [approver, datetime.now(), request_id])
    _history(con, approver, "REJECT_REQUEST", req[0]["golden_id"], req[0]["record_key"], {"reason": reason}, rid)


def _history(con, actor, action, golden_id, record_key, details, receipt_id):
    con.execute("INSERT INTO mdm.audit_history VALUES (?,?,?,?,?,?,?,?)",
                [f"H-{uuid.uuid4().hex[:12]}", datetime.now(), actor, action, golden_id, record_key,
                 canonical(details), receipt_id])
