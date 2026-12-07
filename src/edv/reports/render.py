"""Render the evidence into test artefacts: readiness summary, reconciliation report, executive report, RTM,
test plan, defect report and UAT sign-off pack. Every artefact is hashed into a manifest that the report agent's
signed receipt covers."""

from __future__ import annotations

import csv
import html
import json
from datetime import datetime
from pathlib import Path

from edv.governance.receipts import canonical_bytes, sha256
from edv.governance.supervisor import Supervisor
from edv.pipeline.warehouse import Workspace, rows
from edv.reports.narrative import TemplateWriter, choose_writer, grounding

DOCS = Path(__file__).resolve().parents[3] / "docs"

CSS = """
:root{--bg:#f7f8fa;--card:#fff;--ink:#1c2430;--muted:#5b6675;--line:#dde2e8;--ok:#1f7a4d;--okbg:#e6f4ec;
--bad:#a3261b;--badbg:#fbe9e7;--accent:#1f4e8c}
@media (prefers-color-scheme:dark){:root{--bg:#12161c;--card:#1b2129;--ink:#e6eaf0;--muted:#9aa5b4;--line:#2c3440;
--ok:#5fd39a;--okbg:#173326;--bad:#ff8a7a;--badbg:#3a1d1a;--accent:#8db4ff}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif}
main{max-width:1040px;margin:0 auto;padding:24px 16px 64px}h1{font-size:26px;margin:0 0 4px}
h2{font-size:18px;margin:28px 0 10px;color:var(--accent)}.muted{color:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:12px 0}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}
.kpi b{display:block;font-size:22px}.wrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{text-align:left;padding:6px 8px;
border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--muted);font-weight:600}
.pill{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;font-weight:600}
.ok{background:var(--okbg);color:var(--ok)}.bad{background:var(--badbg);color:var(--bad)}
.verdict{font-size:20px;font-weight:700;padding:10px 14px;border-radius:10px;display:inline-block}
p.narr{white-space:pre-wrap}
"""


def _pill(ok: bool, yes="PASS", no="FAIL") -> str:
    return f'<span class="pill {"ok" if ok else "bad"}">{yes if ok else no}</span>'


def _page(title: str, body: str) -> str:
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport "
            f"content='width=device-width,initial-scale=1'><title>{html.escape(title)}</title><style>{CSS}</style>"
            f"</head><body><main>{body}</main></body></html>")


def _table(headers: list[str], data: list[list]) -> str:
    th = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    trs = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in data)
    return f'<div class="wrap"><table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table></div>'


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:,.2f}"
    return html.escape(str(v))


# ---------------------------------------------------------------- individual artefacts
def readiness_md(ev: dict) -> str:
    r = ev["readiness"]
    lines = [f"# Release readiness summary — batch {ev['batch']}", "",
             f"**Verdict: {r['verdict']}** ({r['passed']} of {r['total']} gates passed)", "",
             f"Gates file SHA-256: `{r['gates_sha256']}`", ""]
    if r["blocked_by_seeded_defect"]:
        lines += [f"Blocked: seeded defect(s) active: {', '.join(ev['active_defects'])}", ""]
    lines += ["| Gate | Criterion | Threshold | Value | Result |", "|---|---|---|---|---|"]
    for g in r["gates"]:
        lines.append(f"| {g['id']} | {g['name']} | {g['threshold']} | {g['value']} | "
                     f"{'PASS' if g['passed'] else 'FAIL'} |")
    open_risks = [g for g in r["gates"] if not g["passed"]]
    lines += ["", "## Open risks and owners", ""]
    owners = {"G04": "MDM lead", "G05": "MDM lead", "G06": "Data stewardship lead", "G12": "Security engineer",
              "G13": "QA lead", "G14": "QA lead"}
    lines += [f"- {g['id']} {g['name']}: {g['value']} (owner: {owners.get(g['id'], 'Data platform lead')})"
              for g in open_risks] or ["- None."]
    return "\n".join(lines) + "\n"


def reconciliation_html(ev: dict) -> str:
    r = ev["reconciliation"]
    rows_ = [[html.escape(c["check"]), c["from"], c["to"], _fmt(c["expected"]), _fmt(c["actual"]),
              _fmt(c["difference"]) if c["difference"] is not None else "", _pill(c["ok"])] for c in r["detail"]]
    loads = [[x["batch_id"], x["source"], x["file"], x["rows_in"], x["rows_loaded"], x["rows_rejected"],
              f"<code>{x['file_sha256'][:16]}…</code>"] for x in ev["load_log"]]
    sttm_cols = [[c, v["checked"], v["mismatches"], _pill(v["mismatches"] == 0)]
                 for c, v in ev["sttm"]["customers"]["per_column"].items()]
    rl = r["record_level_orders"]
    status = [[k, v["rows"], _fmt(v["amount"])] for k, v in r["gold_by_status"].items()]
    body = (f"<h1>Reconciliation report</h1><p class=muted>Batch {ev['batch']} · generated "
            f"{datetime.now():%Y-%m-%d %H:%M}</p>"
            f"<div class=kpis><div class=kpi>Control checks<b>{r['passed']} / {r['checks']}</b></div>"
            f"<div class=kpi>Landing orders<b>{r['landing_orders']:,}</b></div>"
            f"<div class=kpi>Gold orders<b>{r['gold_orders']:,}</b></div>"
            f"<div class=kpi>Landing amount<b>{r['landing_amount']:,.2f}</b></div>"
            f"<div class=kpi>Gold amount<b>{r['gold_amount']:,.2f}</b></div></div>"
            "<h2>Layer-to-layer control totals</h2>"
            + _table(["Check", "From", "To", "Expected", "Actual", "Difference", "Result"], rows_)
            + "<h2>Record-level comparison: landing order ids vs Gold</h2>"
            + _table(["Landing", "Gold", "Matched", "Missing in Gold", "Extra in Gold", "Duplicate ids"],
                     [[rl["left_rows"], rl["right_rows"], rl["matched"], rl["missing_in_right"], rl["extra_in_right"],
                       rl["duplicate_keys_right"]]])
            + "<h2>Gold orders by status</h2>" + _table(["Status", "Orders", "Amount"], status)
            + "<h2>Source-to-target mapping, column by column (silver.customer)</h2>"
            + _table(["Column", "Records checked", "Mismatches", "Result"], sttm_cols)
            + "<h2>Load tracking</h2>"
            + _table(["Batch", "Source", "File", "Rows in", "Loaded", "Rejected", "SHA-256"], loads))
    return _page("Reconciliation report", body)


def executive_html(ev: dict, narrative: str, writer: str, ground: dict, receipt_id: str | None) -> str:
    r = ev["readiness"]
    ok = r["verdict"] == "READY"
    m = ev.get("mdm", {})
    gates = [[g["id"], html.escape(g["name"]), g["threshold"], _fmt(g["value"]), _pill(g["passed"])]
             for g in r["gates"]]
    gov = ev["governance"]
    actors = [[html.escape(k), v] for k, v in gov["by_actor_action"].items()]
    kpis = [("Gates passed", f"{r['passed']} / {r['total']}"),
            ("Reconciliation", f"{ev['reconciliation']['passed']} / {ev['reconciliation']['checks']}"),
            ("BI checks", f"{ev['bi']['passed']} / {ev['bi']['checks']}"),
            ("Net Revenue", f"{ev['bi']['net_revenue']:,.2f}")]
    if m:
        kpis += [("Golden records", f"{m['golden_records']:,}"), ("Match precision", m["precision"]),
                 ("Match recall", m["recall"])]
    kpis.append(("Signed receipts", gov["receipts"]))
    kp = "".join(f"<div class=kpi>{k}<b>{v}</b></div>" for k, v in kpis)
    note = (f"Narrative by {html.escape(writer)}. Grounding check: {ground['numbers_checked']} numbers, "
            f"{len(ground['ungrounded'])} not found in the evidence. "
            + (f"Publication receipt {receipt_id}." if receipt_id else ""))
    body = (f"<h1>Enterprise data validation — executive report</h1><p class=muted>Batch {ev['batch']} · generated "
            f"{datetime.now():%Y-%m-%d %H:%M}</p><p><span class='verdict {'ok' if ok else 'bad'}'>{r['verdict']}</span>"
            f"</p><div class=kpis>{kp}</div><h2>Summary</h2><div class=card><p class=narr>"
            f"{html.escape(narrative)}</p><p class=muted>{note}</p></div><h2>Release gates</h2>"
            + _table(["Gate", "Criterion", "Threshold", "Value", "Result"], gates)
            + "<h2>Decisions under supervisory authority</h2>"
            + _table(["Actor and action", "Decisions"], actors))
    return _page("Executive report", body)


def rtm(ev: dict, out: Path) -> None:
    cov = ev["readiness"]["requirement_coverage"]
    tests = (ev.get("tests") or {}).get("tests", [])
    with (out / "rtm.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["requirement", "area", "text", "test", "test_type", "outcome"])
        for rid, c in cov.items():
            linked = [t for t in tests if rid in t.get("reqs", [])] or [{"nodeid": "", "types": [], "outcome": "NO TEST"}]
            for t in linked:
                w.writerow([rid, c["area"], c["text"], t["nodeid"], "/".join(t.get("types", [])), t["outcome"]])
    data = [[rid, c["area"], html.escape(c["text"]), c["tests"], c["passed"], c["failed"],
             _pill(c["passed"] > 0 and c["failed"] == 0, "COVERED", "GAP")] for rid, c in cov.items()]
    (out / "rtm.html").write_text(_page("Requirements traceability matrix", "<h1>Requirements traceability matrix</h1>"
                                        + _table(["Req", "Area", "Requirement", "Tests", "Passed", "Failed", "Status"],
                                                 data)))


def test_plan(ev: dict) -> str:
    base = (DOCS / "test-plan.md").read_text() if (DOCS / "test-plan.md").exists() else "# Test plan\n"
    tests = (ev.get("tests") or {}).get("tests", [])
    by_type: dict[str, int] = {}
    for t in tests:
        for ty in t.get("types", []) or ["untyped"]:
            by_type[ty] = by_type.get(ty, 0) + 1
    inv = ["", "## Appendix: test inventory (generated)", "", "| Test type | Tests |", "|---|---|"]
    inv += [f"| {k} | {v} |" for k, v in sorted(by_type.items())]
    return base + "\n".join(inv) + "\n"


def defect_report(ev: dict) -> str:
    lines = ["# Defect report", ""]
    dm = ev.get("defect_matrix")
    if dm:
        lines += ["## Seeded defects (does the suite catch realistic bugs?)", "",
                  f"{len(dm['caught'])} of {len(dm['results'])} seeded defects caught.", "",
                  "| Defect | Layer | What goes wrong | Caught | Failing tests (first 3) |", "|---|---|---|---|---|"]
        for d in dm["results"]:
            lines.append(f"| {d['defect']} | {d['layer']} | {d['summary']} | {'yes' if d['caught'] else '**NO**'} | "
                         + "<br>".join(f"`{t}`" for t in d["failing_tests"][:3]) + " |")
    tests = (ev.get("tests") or {}).get("tests", [])
    failing = [t for t in tests if t["outcome"] in ("failed", "error")]
    lines += ["", "## Failing tests in the latest run", ""]
    lines += [f"- `{t['nodeid']}`: {t.get('message', '')[:200]}" for t in failing] or ["- None."]
    log = DOCS / "defect-log.md"
    if log.exists():
        lines += ["", log.read_text()]
    return "\n".join(lines) + "\n"


def uat_pack(ws: Workspace, ev: dict) -> str:
    con = ws.connect()
    try:
        sample = rows(con, """SELECT g.golden_id, g.first_name, g.last_name, g.state, g.member_count, g.provenance,
                              string_agg(x.source || ':' || x.source_key, ', ') AS members
                              FROM mdm.golden g JOIN mdm.xref x ON x.golden_id = g.golden_id AND x.active
                              WHERE g.is_current AND g.member_count >= 3 GROUP BY ALL ORDER BY g.golden_id LIMIT 10""")
    finally:
        con.close()
    tests = [t for t in (ev.get("tests") or {}).get("tests", []) if "uat" in t.get("types", [])]
    lines = ["# UAT sign-off pack", "", f"Batch {ev['batch']}. For business sign-off: check the scenarios and the "
             "sample golden records against the source systems.", "", "## Scenarios", "",
             "| Scenario | Result |", "|---|---|"]
    lines += [f"| {t.get('doc') or t['nodeid']} | {t['outcome'].upper()} |" for t in tests] or ["| (run the test suite) | |"]
    lines += ["", "## Key figures", "", f"- Net Revenue: {ev['bi']['net_revenue']:,.2f}",
              f"- Orders in Gold: {ev['reconciliation']['gold_orders']:,}"]
    if ev.get("mdm"):
        m = ev["mdm"]
        lines.append(f"- Golden records: {m['golden_records']:,} from {m['source_records']:,} source records")
    lines += ["", "## Sample golden records (3+ source records) for review", "",
              "| Golden id | Name | State | Members | Attribute sources |", "|---|---|---|---|---|"]
    for s in sample:
        prov = json.loads(s["provenance"])
        lines.append(f"| {s['golden_id']} | {s['first_name']} {s['last_name']} | {s['state']} | {s['members']} | "
                     f"name: {prov.get('first_name')}, email: {prov.get('email')}, address: {prov.get('address_line')} |")
    lines += ["", "Signed off by: ____________________  Date: __________", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- everything
def write_all(ws: Workspace, ev: dict, prefer_ai: bool = False, writer=None) -> dict:
    out = ws.out
    if writer is None:
        writer, why = choose_writer(prefer_ai)
    else:
        why = "supplied"
    summary = summarise(ev)
    try:
        text = writer.write(summary)
        writer_name = writer.name
    except Exception as exc:  # the template is always available
        text, writer_name = TemplateWriter().write(summary), f"deterministic template ({exc})"
    ground = grounding(text, summary)
    con = ws.connect()
    try:
        sup = Supervisor(ws, con)
        d = sup.decide("report-agent", "PUBLISH_REPORT", "executive_report", {"grounded": ground["grounded"],
                                                                            "writer": writer_name})
        sup.record([d], kind="DECISION")
        if d.outcome != "APPROVED":
            rejected = text
            text = TemplateWriter().write(summary)
            ground = {**grounding(text, summary), "rejected_ai_numbers": ground["ungrounded"]}
            writer_name = f"deterministic template (AI narrative rejected: ungrounded {ground['rejected_ai_numbers']})"
            (out / "rejected_narrative.txt").write_text(rejected)
        files = {
            "evidence.json": json.dumps(ev, indent=1, default=str, sort_keys=True),
            "evidence_summary.json": json.dumps(summary, indent=1, default=str, sort_keys=True),
            "readiness_summary.md": readiness_md(ev),
            "reconciliation_report.html": reconciliation_html(ev),
            "test_plan.md": test_plan(ev),
            "defect_report.md": defect_report(ev),
            "uat_signoff_pack.md": uat_pack(ws, ev),
            "narrative.txt": text,
        }
        for name, content in files.items():
            (out / name).write_text(content)
        rtm(ev, out)
        manifest = {p.name: sha256(p.read_bytes()) for p in sorted(out.iterdir())
                    if p.is_file() and p.name not in ("manifest.json", "executive_report.html")}
        pub = sup.decide("report-agent", "PUBLISH_REPORT", "report_pack", {"grounded": ground["grounded"]})
        receipt = sup.record([pub], kind="PUBLICATION")
        (out / "executive_report.html").write_text(executive_html(ev, text, writer_name, ground, receipt["receipt_id"]))
        manifest["executive_report.html"] = sha256((out / "executive_report.html").read_bytes())
        (out / "manifest.json").write_text(json.dumps({"files": manifest, "receipt_id": receipt["receipt_id"],
                                                       "manifest_sha256": sha256(canonical_bytes(manifest))}, indent=1))
    finally:
        con.close()
    return {"writer": writer_name, "writer_choice": why, "grounding": ground, "files": sorted(manifest),
            "verdict": ev["readiness"]["verdict"]}


def summarise(ev: dict) -> dict:
    """The only data the narrative writer sees: aggregate numbers and gate results, no records, no PII."""
    s = {"readiness": {k: ev["readiness"][k] for k in ("verdict", "passed", "total")}
         | {"gates": [{k: g[k] for k in ("id", "name", "passed", "value")} for g in ev["readiness"]["gates"]]},
         "reconciliation": {k: ev["reconciliation"][k] for k in ("checks", "passed", "landing_orders",
                                                                  "landing_amount", "gold_orders", "gold_amount")},
         "bi": {k: ev["bi"][k] for k in ("checks", "passed", "net_revenue")},
         "governance": {k: ev["governance"][k] for k in ("decisions", "approved", "escalated", "denied", "receipts")},
         "data_quality": {"rules": ev["data_quality"]["rules"], "passed": ev["data_quality"]["passed"]},
         "batch": ev["batch"]}
    if ev.get("mdm"):
        s["mdm"] = {k: ev["mdm"][k] for k in ("source_records", "golden_records", "precision", "recall",
                                               "open_tasks", "split_people")}
    if ev.get("security"):
        s["security"] = {"checks": ev["security"]["checks"], "passed": ev["security"]["passed"]}
    return s
