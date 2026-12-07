"""Shared fixtures.

``built`` creates one workspace per session the way production would run: historical batch, stewardship,
re-apply, incremental batch, stewardship, re-apply. Read-only tests share its connection; tests that change data
get a private copy (``scratch``). ``pgdsn`` provides PostgreSQL with both serving environments deployed.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from edv.demo import resolve_open_tasks
from edv.governance.supervisor import Supervisor
from edv.pipeline import runner
from edv.pipeline.warehouse import Workspace
from edv.synth import generate, load_truth


def build_workspace(root: Path) -> dict:
    generate(root)
    ws = Workspace(root)
    truth = load_truth(root)
    log = {}
    for batch in (1, 2):
        log[f"batch{batch}"] = runner.run(ws, batch)
        con = ws.connect()
        try:
            log[f"steward{batch}"] = resolve_open_tasks(con, Supervisor(ws, con), truth["record_entity"])
        finally:
            con.close()
        log[f"reapply{batch}"] = runner.run(ws, batch, steps=("mdm", "gold", "publish"))
    return log


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("edv") / "ws"
    log = build_workspace(root)
    return {"root": root, "log": log, "truth": load_truth(root)}


@pytest.fixture(scope="session")
def ws(built):
    return Workspace(built["root"])


@pytest.fixture(scope="session")
def truth(built):
    return built["truth"]


@pytest.fixture(scope="session")
def con(ws):
    c = ws.connect()
    yield c
    c.close()


@pytest.fixture
def scratch(ws, con, tmp_path):
    """A private copy of the built workspace for tests that change data."""
    con.execute("CHECKPOINT")
    dst = tmp_path / "ws"
    shutil.copytree(ws.root, dst)
    w = Workspace(dst)
    c = w.connect()
    yield w, c
    c.close()


@pytest.fixture(scope="session")
def pgdsn(ws, con):
    from edv.security import pg
    from edv.security.run import deploy_and_publish

    if not pg.available():
        if os.environ.get("EDV_REQUIRE_PG"):
            pytest.fail("PostgreSQL required (EDV_REQUIRE_PG=1) but not available")
        pytest.skip("no PostgreSQL available")
    con.execute("CHECKPOINT")
    with pg.cluster() as dsn:
        # the session connection holds the DuckDB file; publish through it
        from edv.security import deploy, serving

        sup = Supervisor(ws, con)
        deploy.deploy(dsn, "dev", sup)
        req = sup.decide("deploy-agent", "DEPLOY_SCHEMA", "edv_prod",
                         {"env": "prod", "checksums_valid": True, "in_order": True})
        sup.record([req], kind="DEPLOYMENT")
        deploy.deploy(dsn, "prod", sup, approval=sup.approve_escalation(req, "dana.release"))
        serving.publish(con, dsn, "dev")
        serving.publish(con, dsn, "prod")
        _ = deploy_and_publish  # the CLI path is exercised in test_cli
        yield dsn


# ---------------------------------------------------------------- results for the RTM and reports
_RESULTS: list[dict] = []
TYPES = {"functional", "integration", "system", "regression", "reconciliation", "dq", "security", "uat",
         "governance", "bi", "mdm", "etl", "mapping", "stewardship"}


def pytest_collection_modifyitems(items):
    """Attach requirement ids, test types and the scenario line to each test; they travel with the report, which
    also works when xdist runs the tests in worker processes."""
    for it in items:
        doc = (it.function.__doc__ or "").strip().splitlines() if getattr(it, "function", None) else []
        it.user_properties += [("reqs", [r for m in it.iter_markers("req") for r in m.args]),
                               ("types", sorted({m.name for m in it.iter_markers() if m.name in TYPES})),
                               ("doc", doc[0] if doc else "")]


def pytest_runtest_logreport(report):
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        props = dict(report.user_properties)
        if "reqs" not in props:
            return
        outcome = report.outcome if report.when == "call" else ("skipped" if report.skipped else "error")
        _RESULTS.append({"nodeid": report.nodeid, "outcome": outcome, "reqs": props["reqs"], "types": props["types"],
                         "doc": props["doc"], "message": str(report.longrepr)[-500:] if report.failed else ""})


def pytest_sessionfinish(session):
    path = os.environ.get("EDV_RESULTS_FILE")
    if not path or hasattr(session.config, "workerinput"):  # only the controlling process writes
        return
    summary = {k: sum(1 for r in _RESULTS if r["outcome"] == k) for k in ("passed", "failed", "skipped", "error")}
    summary["errors"] = summary.pop("error")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps({"summary": summary, "tests": _RESULTS}, indent=1))
