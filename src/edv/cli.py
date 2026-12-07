"""edv: enterprise data validation platform command line."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from edv import defects


def _ws(args):
    from edv.pipeline.warehouse import Workspace

    return Workspace(Path(args.workspace))


def _truth(args):
    from edv.synth import load_truth

    t = Path(args.truth) if getattr(args, "truth", None) else Path(args.workspace)
    return load_truth(t) if (t / "truth").exists() else None


def _print(obj):
    print(json.dumps(obj, indent=1, default=str))


def cmd_generate(args):
    from edv.synth import generate

    _print(generate(Path(args.out), seed=args.seed))


def cmd_run(args):
    from edv.pipeline import runner

    steps = ("mdm", "gold", "publish") if args.reapply else None
    _print(runner.run(_ws(args), args.batch, resume=args.resume, fail_at=args.fail_at, env=args.env,
                      force=args.force, steps=steps))


def cmd_steward(args):
    from edv.governance.supervisor import Supervisor
    from edv.pipeline import stewardship

    ws = _ws(args)
    con = ws.connect()
    try:
        sup = Supervisor(ws, con)
        if args.action == "tasks":
            _print(stewardship.open_tasks(con)[: args.limit])
        elif args.action == "decide":
            _print({"receipt": stewardship.decide_match(con, sup, args.task, args.user, args.decision)})
        elif args.action == "request-override":
            _print({"request": stewardship.request_override(con, sup, args.user, args.golden, args.attribute,
                                                            args.value, args.reason)})
        elif args.action == "request-unmerge":
            _print({"request": stewardship.request_unmerge(con, sup, args.user, args.record, args.reason)})
        elif args.action == "approve":
            _print({"receipt": stewardship.approve(con, sup, args.request, args.user)})
    finally:
        con.close()


def cmd_validate(args):
    from edv.reports.evidence import collect

    ev = collect(_ws(args), _truth(args))
    _print({"readiness": {k: ev["readiness"][k] for k in ("verdict", "passed", "total")},
            "gates": [(g["id"], g["name"], g["value"], g["passed"]) for g in ev["readiness"]["gates"]]})
    return 0 if ev["readiness"]["verdict"] == "READY" else 5


def cmd_serve(args):
    from edv.security import pg
    from edv.security.run import deploy_and_publish, run_checks

    ws = _ws(args)
    with pg.cluster() as dsn:
        _print(deploy_and_publish(ws, dsn, args.approve_as))
        res = run_checks(ws, dsn)
    _print({"checks": res["checks"], "passed": res["passed"],
            "failed": [k for k, v in res["detail"].items() if not v["ok"]]})
    return 0 if res["checks"] == res["passed"] else 1


def cmd_report(args):
    from edv.reports.evidence import collect
    from edv.reports.render import write_all

    ws = _ws(args)
    ev = collect(ws, _truth(args))
    res = write_all(ws, ev, prefer_ai=args.ai)
    _print(res)
    print(f"reports written to {ws.out}")


def cmd_verify(args):
    from edv.governance.receipts import verify_ledger

    ws = _ws(args)
    res = verify_ledger(ws.evidence / "receipts.jsonl", (ws.evidence / "keys" / "signing.pub").read_bytes())
    _print(res)
    return 0 if res["ok"] else 1


def cmd_release_check(args):
    if defects.any_active():
        print(f"refusing: seeded defect(s) active: {defects.any_active()}", file=sys.stderr)
        return 2
    return cmd_validate(args)


def cmd_demo(args):
    """End to end: generate, historical load, stewardship, incremental load, security, reports."""
    from edv.demo import resolve_open_tasks
    from edv.governance.supervisor import Supervisor
    from edv.pipeline import runner
    from edv.pipeline.warehouse import Workspace
    from edv.synth import generate, load_truth

    root = Path(args.workspace)
    if root.exists() and args.fresh:
        shutil.rmtree(root)
    generate(root)
    ws = Workspace(root)
    truth = load_truth(root)
    steps = {}
    for batch in (1, 2):
        steps[f"batch_{batch}"] = runner.run(ws, batch)["mdm"]
        con = ws.connect()
        try:
            steps[f"stewardship_{batch}"] = resolve_open_tasks(con, Supervisor(ws, con), truth["record_entity"])
        finally:
            con.close()
        steps[f"reapply_{batch}"] = runner.run(ws, batch, steps=("mdm", "gold", "publish"))["mdm"]
    _print(steps)
    if not args.skip_security:
        from edv.security import pg

        if pg.available():
            from edv.security.run import deploy_and_publish, run_checks

            with pg.cluster() as dsn:
                deploy_and_publish(ws, dsn, "dana.release")
                sec = run_checks(ws, dsn)
            print(f"security: {sec['passed']}/{sec['checks']} checks passed")
        else:
            print("security: skipped (no PostgreSQL available)")
    args.truth = None
    args.ai = args.ai
    cmd_report(args)


def cmd_defects(args):
    from edv.defect_matrix import run_matrix

    res = run_matrix(Path(args.workspace), only=args.only)
    _print({"caught": res["caught"], "missed": res["missed"]})
    return 0 if not res["missed"] else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="edv", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    def ws_arg(sp):
        sp.add_argument("--workspace", "-w", default="workspace")

    g = sub.add_parser("generate", help="write synthetic landing files and the hidden truth")
    g.add_argument("--out", default="workspace")
    g.add_argument("--seed", type=int, default=20261207)
    g.set_defaults(fn=cmd_generate)

    r = sub.add_parser("run", help="run a batch through bronze, silver, MDM, gold and publication")
    ws_arg(r)
    r.add_argument("--batch", type=int, default=1)
    r.add_argument("--resume", help="resume a failed run from its failed step")
    r.add_argument("--fail-at", choices=["bronze", "silver", "mdm", "gold", "publish"],
                   help="simulate a failure (recovery testing)")
    r.add_argument("--env", default="dev", choices=["dev", "test", "prod"])
    r.add_argument("--force", action="store_true", help="replace an already-loaded batch")
    r.add_argument("--reapply", action="store_true", help="re-run MDM, Gold and publication only (after stewardship)")
    r.set_defaults(fn=cmd_run)

    s = sub.add_parser("steward", help="stewardship: tasks, decisions, overrides, unmerges, approvals")
    ws_arg(s)
    s.add_argument("action", choices=["tasks", "decide", "request-override", "request-unmerge", "approve"])
    s.add_argument("--user", default="ana.steward")
    s.add_argument("--task")
    s.add_argument("--decision", choices=["MERGE", "NO_MERGE"])
    s.add_argument("--golden")
    s.add_argument("--attribute")
    s.add_argument("--value")
    s.add_argument("--record")
    s.add_argument("--request")
    s.add_argument("--reason", default="")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(fn=cmd_steward)

    v = sub.add_parser("validate", help="run every validation and evaluate the release gates")
    ws_arg(v)
    v.add_argument("--truth", help="directory holding truth/ (defaults to the workspace)")
    v.set_defaults(fn=cmd_validate)

    sv = sub.add_parser("serve", help="deploy dev and prod serving databases, publish Gold, run security checks")
    ws_arg(sv)
    sv.add_argument("--approve-as", help="release manager approving the production deployment")
    sv.set_defaults(fn=cmd_serve)

    rp = sub.add_parser("report", help="write the test artefacts and the executive report")
    ws_arg(rp)
    rp.add_argument("--truth")
    rp.add_argument("--ai", action="store_true", help="ask Claude to write the narrative (grounding-checked)")
    rp.set_defaults(fn=cmd_report)

    vf = sub.add_parser("verify", help="verify the signed receipt ledger")
    ws_arg(vf)
    vf.set_defaults(fn=cmd_verify)

    rc = sub.add_parser("release-check", help="exit 0 only if every release gate passes")
    ws_arg(rc)
    rc.add_argument("--truth")
    rc.set_defaults(fn=cmd_release_check)

    d = sub.add_parser("demo", help="end-to-end demo in a fresh workspace")
    ws_arg(d)
    d.add_argument("--fresh", action="store_true")
    d.add_argument("--ai", action="store_true")
    d.add_argument("--skip-security", action="store_true")
    d.set_defaults(fn=cmd_demo)

    dm = sub.add_parser("defects", help="run the suite against each seeded defect; every one must be caught")
    ws_arg(dm)
    dm.add_argument("--only", nargs="*")
    dm.set_defaults(fn=cmd_defects)

    args = p.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
