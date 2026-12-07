"""Deploy both serving environments, publish Gold, and run every security check. Writes out/security.json."""

from __future__ import annotations

import json

from edv.governance.supervisor import Supervisor
from edv.pipeline.warehouse import Workspace
from edv.security import checks, deploy, serving


def deploy_and_publish(ws: Workspace, dsn: str, approver: str | None, envs=("dev", "prod")) -> dict:
    out = {}
    con = ws.connect()
    try:
        sup = Supervisor(ws, con)
        for env in envs:
            approval = None
            if env == "prod":
                p = deploy.plan()
                req = sup.decide("deploy-agent", "DEPLOY_SCHEMA", "edv_prod",
                                 {"env": env, "checksums_valid": p["checksums_valid"], "in_order": p["in_order"]})
                sup.record([req], kind="DEPLOYMENT")
                if req.outcome == "ESCALATED" and approver:
                    approval = sup.approve_escalation(req, approver)
            out[env] = {"deploy": deploy.deploy(dsn, env, sup, approval=approval),
                        "publish": serving.publish(con, dsn, env)}
    finally:
        con.close()
    return out


def run_checks(ws: Workspace, dsn: str) -> dict:
    results = {
        "access_matrix_dev": checks.access_matrix(dsn, "dev"),
        "access_matrix_prod": checks.access_matrix(dsn, "prod"),
        "pii_denied_bi_reader": checks.pii_column_denied(dsn, "prod", "edv_bi_reader"),
        "pii_denied_analyst_east": checks.pii_column_denied(dsn, "prod", "edv_analyst_east"),
        "row_level_security": checks.row_level_security(dsn, "prod"),
        "environment_separation": checks.environment_separation(dsn),
        "nonprod_pii_scan": checks.nonprod_pii_scan(dsn, "dev"),
    }
    summary = {"checks": len(results), "passed": sum(r["ok"] for r in results.values()), "detail": results}
    (ws.out / "security.json").write_text(json.dumps(summary, indent=1, default=str))
    return summary
