"""Executive narrative, written by Claude when available, and always checked against the evidence.

The writer gets only the evidence summary (numbers and gate results, no PII). Whatever it writes, every number in
the narrative must appear in that evidence (allowing for rounding and percent formatting), or the report agent's
PUBLISH_REPORT request is denied and the deterministic template narrative is published instead, with the reason.

Credentials: ``ant auth login`` or ``ANTHROPIC_API_KEY``. With neither, the template writer is used.
"""

from __future__ import annotations

import json
import os
import re


def model() -> str | None:
    """The Claude model ID to use, from ``EDV_CLAUDE_MODEL`` (deployment configuration, not code)."""
    return os.environ.get("EDV_CLAUDE_MODEL") or None
SYSTEM = """You write the executive summary of a data-validation release report for business and IT leaders.
Use only the facts in the evidence JSON. Do not introduce any number that is not in the evidence; do not estimate,
extrapolate or round in a way that creates new figures. Lead with the readiness verdict and why. Then cover, in plain
prose with short paragraphs: data reconciliation, master-data matching and stewardship, BI accuracy, security, and
governance of automated decisions. Name each failing gate and its owner action. 250 to 400 words. No headings
beyond one title line, no tables, no bullet lists."""


class TemplateWriter:
    name = "deterministic template"

    def write(self, ev: dict) -> str:
        g = ev["readiness"]
        failing = [x for x in g["gates"] if not x["passed"]]
        r, m, b = ev["reconciliation"], ev.get("mdm", {}), ev["bi"]
        lines = [f"Release readiness: {g['verdict']}.",
                 f"{g['passed']} of {g['total']} release gates passed"
                 + (". Failing: " + "; ".join(f"{x['id']} {x['name']}" for x in failing) + "." if failing else ".")]
        lines.append(f"Reconciliation: {r['passed']} of {r['checks']} control checks agree from landing files to Gold; "
                     f"{r['landing_orders']} orders worth {r['landing_amount']:.2f} reached Gold as "
                     f"{r['gold_orders']} orders worth {r['gold_amount']:.2f}.")
        if m:
            lines.append(f"Master data: {m['source_records']} source records resolved to {m['golden_records']} golden "
                         f"records. Matching precision is {m['precision']} and recall {m['recall']}; "
                         f"{m['open_tasks']} stewardship tasks remain open.")
        lines.append(f"BI: {b['passed']} of {b['checks']} semantic-model checks agree with source control totals and "
                     f"approved calculations; Net Revenue is {b['net_revenue']:.2f}.")
        s = ev.get("security")
        if s:
            lines.append(f"Security: {s['passed']} of {s['checks']} access, privacy and environment checks passed.")
        gv = ev["governance"]
        lines.append(f"Governance: {gv['decisions']} automated and human decisions were checked by the supervisor "
                     f"({gv['approved']} approved, {gv['escalated']} escalated to a person, {gv['denied']} denied), "
                     f"covered by {gv['receipts']} signed receipts that verify end to end.")
        return "\n\n".join(lines)


class ClaudeWriter:
    def __init__(self, client=None, model_id: str | None = None):
        import anthropic  # imported lazily: the platform runs without the SDK

        self.model = model_id or model()
        if not self.model:
            raise WriterUnavailable("EDV_CLAUDE_MODEL is not set")
        self.name = f"Claude ({self.model})"
        self.anthropic = anthropic
        self.client = client or anthropic.Anthropic()

    def write(self, ev: dict) -> str:
        a = self.anthropic
        try:
            resp = self.client.beta.messages.create(
                model=self.model, max_tokens=4000, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                output_config={"effort": "medium"}, system=SYSTEM,
                messages=[{"role": "user", "content": "Evidence JSON:\n" + json.dumps(ev, sort_keys=True)}])
        except a.AuthenticationError as e:
            raise WriterUnavailable("Claude credentials rejected") from e
        except a.RateLimitError as e:
            raise WriterUnavailable("Claude rate limit reached after retries") from e
        except a.APIStatusError as e:
            raise WriterUnavailable(f"Claude API error {e.status_code}") from e
        except a.APIConnectionError as e:
            raise WriterUnavailable("Claude API unreachable") from e
        if resp.stop_reason == "refusal":
            raise WriterUnavailable("Claude declined the request")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise WriterUnavailable("Claude returned no text")
        return text


class WriterUnavailable(RuntimeError):
    pass


def choose_writer(prefer_ai: bool):
    if not prefer_ai:
        return TemplateWriter(), "AI narrative not requested"
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return TemplateWriter(), "anthropic SDK not installed"
    if not model():
        return TemplateWriter(), "EDV_CLAUDE_MODEL not set (the Claude model ID to use)"
    has_creds = any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"))
    has_creds = has_creds or os.path.exists(os.path.expanduser("~/.config/anthropic"))
    if not has_creds:
        return TemplateWriter(), "no Claude credentials (run `ant auth login` or set ANTHROPIC_API_KEY)"
    return ClaudeWriter(), "Claude"


# ---------------------------------------------------------------- grounding
NUM = re.compile(r"(?<![\w-])\$?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(%?)(?![\w-])")


def _flatten(obj, out: list):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            _flatten(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _flatten(v, out)
    elif isinstance(obj, str):
        for m in NUM.finditer(obj):
            out.append(float((m.group(1) + (m.group(2) or "")).replace(",", "")))


def allowed_numbers(ev: dict) -> set[str]:
    vals: list[float] = []
    _flatten(ev, vals)
    allowed = set()
    for v in vals:
        reps = {v, round(v, 2), round(v, 1), round(v)}
        if 0 <= v <= 1:
            reps |= {round(v * 100, 2), round(v * 100, 1), round(v * 100)}
        for r in reps:
            allowed.add(f"{r:.2f}")
    return allowed


def grounding(text: str, ev: dict) -> dict:
    allowed = allowed_numbers(ev)
    found, ungrounded = [], []
    for m in NUM.finditer(text):
        raw = m.group(0)
        val = float((m.group(1) + (m.group(2) or "")).replace(",", ""))
        found.append(raw)
        if f"{val:.2f}" not in allowed:
            ungrounded.append(raw)
    return {"numbers_checked": len(found), "ungrounded": ungrounded, "grounded": not ungrounded}
