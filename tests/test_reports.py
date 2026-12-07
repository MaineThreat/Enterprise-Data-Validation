"""Test artefacts, readiness and executive reports, and the grounding check on AI-written narrative."""

import csv
import json
from types import SimpleNamespace

import pytest

from edv.governance.receipts import canonical_bytes, sha256, verify_ledger
from edv.reports import evidence, narrative, render

pytestmark = pytest.mark.governance

ARTEFACTS = {"evidence.json", "evidence_summary.json", "readiness_summary.md", "reconciliation_report.html",
             "test_plan.md", "defect_report.md", "uat_signoff_pack.md", "narrative.txt", "rtm.csv", "rtm.html",
             "executive_report.html"}


class StubClaude:
    """Stands in for ``anthropic.Anthropic()``: records the request and returns a canned response."""

    def __init__(self, text="", stop_reason="end_turn"):
        self.calls = []
        self.text, self.stop_reason = text, stop_reason
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason=self.stop_reason,
                               content=[SimpleNamespace(type="text", text=self.text)] if self.text else [])


@pytest.fixture(scope="module")
def ev(built):
    from edv.pipeline.warehouse import Workspace

    return evidence.collect(Workspace(built["root"]), built["truth"])


@pytest.mark.req("GOV-04", "ART-01")
def test_report_pack_is_complete_and_its_manifest_verifies(scratch, ev):
    w, c = scratch
    c.close()
    res = render.write_all(w, ev, writer=narrative.TemplateWriter())
    files = {p.name for p in w.out.iterdir()}
    assert ARTEFACTS <= files
    man = json.loads((w.out / "manifest.json").read_text())
    for name, digest in man["files"].items():
        assert sha256((w.out / name).read_bytes()) == digest, name
    assert man["manifest_sha256"] == sha256(canonical_bytes(man["files"]))
    ledger = [json.loads(x) for x in (w.evidence / "receipts.jsonl").read_text().splitlines()]
    assert ledger[-1]["receipt_id"] == man["receipt_id"] and ledger[-1]["kind"] == "PUBLICATION"
    assert verify_ledger(w.evidence / "receipts.jsonl", (w.evidence / "keys" / "signing.pub").read_bytes())["ok"]
    assert res["grounding"]["grounded"]


@pytest.mark.req("ART-01")
def test_rtm_lists_every_requirement(scratch, ev):
    w, c = scratch
    c.close()
    render.rtm(ev, w.out)
    rows = list(csv.DictReader((w.out / "rtm.csv").open()))
    ids = {r["id"] for r in evidence.load_yaml(evidence.REQUIREMENTS)["requirements"]}
    assert {r["requirement"] for r in rows} >= ids


@pytest.mark.req("GOV-04")
def test_readiness_gates_are_evaluated_from_evidence(ev):
    r = ev["readiness"]
    names = {g["id"] for g in r["gates"]}
    assert len(names) == r["total"] >= 12
    data_gates = [g for g in r["gates"] if g["value"] != "not run"]
    assert all(g["passed"] for g in data_gates), [g for g in data_gates if not g["passed"]]


@pytest.mark.req("GOV-04")
def test_summary_given_to_the_writer_holds_no_records_or_pii(ev):
    s = json.dumps(render.summarise(ev))
    assert "@" not in s and "golden_id" not in s and "first_name" not in s
    assert len(s) < 4000


@pytest.mark.req("GOV-05")
def test_grounding_accepts_numbers_from_the_evidence_and_rejects_others(ev):
    s = render.summarise(ev)
    good = narrative.TemplateWriter().write(s)
    assert narrative.grounding(good, s)["grounded"]
    bad = good + f"\n\nNet Revenue grew 12.5% to {s['bi']['net_revenue'] + 1000:,.2f}."
    g = narrative.grounding(bad, s)
    assert not g["grounded"] and "12.5%" in g["ungrounded"]


@pytest.mark.req("GOV-05")
def test_an_ungrounded_ai_narrative_is_not_published(scratch, ev):
    w, c = scratch
    c.close()
    s = render.summarise(ev)
    stub = StubClaude(text=f"Release readiness: {s['readiness']['verdict']}. Revenue rose 37% to 999,999.99.")
    res = render.write_all(w, ev, writer=narrative.ClaudeWriter(client=stub, model_id="test-model"))
    assert "AI narrative rejected" in res["writer"]
    assert (w.out / "rejected_narrative.txt").read_text().startswith("Release readiness")
    assert "999,999.99" not in (w.out / "narrative.txt").read_text()
    con = w.connect()
    try:
        outcomes = [r[0] for r in con.execute("SELECT outcome FROM governance.decision WHERE actor = 'report-agent' "
                                              "ORDER BY ts").fetchall()]
    finally:
        con.close()
    assert "DENIED" in outcomes


@pytest.mark.req("GOV-05")
def test_a_grounded_ai_narrative_is_published_with_its_writer_named(scratch, ev):
    w, c = scratch
    c.close()
    s = render.summarise(ev)
    stub = StubClaude(text=narrative.TemplateWriter().write(s).replace("Release readiness", "Readiness"))
    res = render.write_all(w, ev, writer=narrative.ClaudeWriter(client=stub, model_id="test-model"))
    assert res["writer"].startswith("Claude") and res["grounding"]["grounded"]
    call = stub.calls[0]
    assert call["model"] == "test-model" and "output_config" in call
    assert "Evidence JSON" in call["messages"][0]["content"]


@pytest.mark.req("GOV-05")
@pytest.mark.parametrize("stub", [StubClaude(stop_reason="refusal"), StubClaude(text="")])
def test_refusals_and_empty_answers_fall_back_to_the_template(scratch, ev, stub):
    w, c = scratch
    c.close()
    res = render.write_all(w, ev, writer=narrative.ClaudeWriter(client=stub, model_id="test-model"))
    assert res["writer"].startswith("deterministic template") and res["grounding"]["grounded"]


@pytest.mark.req("GOV-05")
def test_without_credentials_the_template_writer_is_chosen(monkeypatch, tmp_path):
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("EDV_CLAUDE_MODEL", raising=False)
    assert "EDV_CLAUDE_MODEL" in narrative.choose_writer(prefer_ai=True)[1]
    monkeypatch.setenv("EDV_CLAUDE_MODEL", "some-model")
    w, why = narrative.choose_writer(prefer_ai=True)
    assert isinstance(w, narrative.TemplateWriter) and "credentials" in why
    assert narrative.choose_writer(prefer_ai=False)[1] == "AI narrative not requested"
