"""Supervisory authority over autonomous decisions.

Agents (match, publish, deploy, report) never act on their own authority. Each proposed action goes to the
supervisor, which answers APPROVED, ESCALATED (a person with the named role must approve) or DENIED, with reasons.
Every outcome is written to ``governance.decision`` and covered by a signed receipt.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from edv import defects
from edv.governance.receipts import KeyStore, Ledger, canonical_bytes, sha256
from edv.pipeline.warehouse import CONFIG_DIR, Workspace, bulk_insert, canonical, load_config

POLICY_FILES = ("authority.yaml", "mdm.yaml")


def policy_sha256() -> str:
    return sha256(b"".join((CONFIG_DIR / f).read_bytes() for f in POLICY_FILES))


class PolicyChanged(RuntimeError):
    pass


class NotAuthorised(PermissionError):
    pass


@dataclass
class Decision:
    actor: str
    action: str
    subject: str
    outcome: str  # APPROVED | ESCALATED | DENIED
    reasons: list[str]
    facts: dict = field(default_factory=dict)
    escalate_to: str | None = None
    decision_id: str = field(default_factory=lambda: f"D-{uuid.uuid4().hex[:12]}")
    receipt_id: str | None = None

    def as_dict(self) -> dict:
        return {"decision_id": self.decision_id, "actor": self.actor, "action": self.action, "subject": self.subject,
                "outcome": self.outcome, "reasons": self.reasons, "facts": self.facts, "escalate_to": self.escalate_to}


class Supervisor:
    def __init__(self, ws: Workspace, con):
        self.ws = ws
        self.con = con
        self.policy = load_config("authority.yaml")
        self.policy_sha = policy_sha256()  # locked for the supervisor's lifetime
        self.ledger = Ledger(ws.evidence / "receipts.jsonl", KeyStore(ws.evidence / "keys"))

    # ------------------------------------------------------------------ deciding
    def _check_lock(self):
        if policy_sha256() != self.policy_sha:
            raise PolicyChanged("authority or match policy changed during the run; restart under the new policy")

    def role_of(self, user: str) -> str | None:
        return self.policy["users"].get(user)

    def decide(self, actor: str, action: str, subject: str, facts: dict | None = None) -> Decision:
        self._check_lock()
        facts = dict(facts or {})
        agent = self.policy["agents"].get(actor)
        if agent is not None:
            return self._decide_agent(actor, agent, action, subject, facts)
        role = self.role_of(actor)
        if role is None:
            return Decision(actor, action, subject, "DENIED", ["unknown actor"], facts)
        if action not in self.policy["roles"][role] and not defects.active("supervisor-skips-authority"):
            return Decision(actor, action, subject, "DENIED", [f"role {role} may not {action}"], facts)
        return Decision(actor, action, subject, "APPROVED", [f"within authority of role {role}"], facts)

    def _decide_agent(self, actor, agent, action, subject, facts) -> Decision:
        rule = agent.get(action)
        if rule is None:
            if defects.active("supervisor-skips-authority"):
                return Decision(actor, action, subject, "APPROVED", ["no rule"], facts)
            return Decision(actor, action, subject, "DENIED", [f"{actor} has no authority for {action}"], facts)
        reasons, escalate = [], []
        missing = [k for k in rule.get("require_true", []) if facts.get(k) is not True]
        if missing:
            return Decision(actor, action, subject, "DENIED", [f"precondition not met: {m}" for m in missing], facts)
        if "min_confidence" in rule and float(facts.get("confidence", 0)) < rule["min_confidence"]:
            escalate.append(f"confidence {facts.get('confidence')} below {rule['min_confidence']}")
        for flag in rule.get("escalate_if_flagged", []):
            if facts.get(flag):
                escalate.append(f"flag {flag}")
        if "max_cluster_size" in rule and int(facts.get("cluster_size", 0)) > rule["max_cluster_size"]:
            escalate.append(f"cluster size {facts.get('cluster_size')} above {rule['max_cluster_size']}")
        if facts.get("env") in rule.get("escalate_if_env", []):
            escalate.append(f"{facts.get('env')} needs human approval")
        if escalate:
            return Decision(actor, action, subject, "ESCALATED", escalate, facts, escalate_to=rule.get("escalate_to"))
        reasons.append("within delegated authority")
        return Decision(actor, action, subject, "APPROVED", reasons, facts)

    def approve_escalation(self, decision: Decision, approver: str) -> Decision:
        """A person with the escalation role turns an ESCALATED decision into APPROVED (or not)."""
        self._check_lock()
        if decision.outcome != "ESCALATED":
            raise ValueError("only escalated decisions need approval")
        role = self.role_of(approver)
        needed = f"APPROVE_{decision.action}"
        if role != decision.escalate_to and not (role and needed in self.policy["roles"].get(role, [])):
            raise NotAuthorised(f"{approver} ({role}) cannot approve {decision.action}; needs {decision.escalate_to}")
        approved = Decision(decision.actor, decision.action, decision.subject, "APPROVED",
                            decision.reasons + [f"approved by {approver} ({role})"], decision.facts)
        self.record([approved], kind="APPROVAL", actor=approver)
        return approved

    # ------------------------------------------------------------------ evidence
    def record(self, decisions: list[Decision], kind: str = "DECISION", actor: str | None = None,
               run_id: str | None = None) -> dict | None:
        """Write decisions and one signed receipt covering all of them (digest of the canonical decision list)."""
        if not decisions:
            return None
        payload = [d.as_dict() for d in decisions]
        counts: dict[str, int] = {}
        for d in decisions:
            counts[d.outcome] = counts.get(d.outcome, 0) + 1
        first = decisions[0]
        subject = first.subject if len(decisions) == 1 else f"{len(decisions)} decisions"
        outcome = first.outcome if len(decisions) == 1 else ",".join(f"{k}={v}" for k, v in sorted(counts.items()))
        receipt = self.ledger.append(kind, actor or first.actor, first.action, subject, outcome, self.policy_sha,
                                     evidence={"decisions": payload},
                                     extra={"decisions_sha256": sha256(canonical_bytes({"decisions": payload})),
                                            "decision_count": len(decisions)})
        now = datetime.now()
        for d in decisions:
            d.receipt_id = receipt["receipt_id"]
        bulk_insert(self.con, "governance.decision",
                    [[d.decision_id, now, d.actor, d.action, d.subject, d.outcome, canonical(d.reasons),
                      canonical(d.facts), d.receipt_id, run_id] for d in decisions])
        return receipt
