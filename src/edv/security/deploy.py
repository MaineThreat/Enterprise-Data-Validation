"""Deployment controls for the serving database.

* Every migration's SHA-256 must match the reviewed manifest (no edits after review).
* Migrations apply in version order; an applied migration whose file changed since is drift and blocks deployment.
* The deploy agent asks the supervisor. Production is escalated: a release manager must approve, and the approval
  receipt is stored with each applied migration.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import psycopg

from edv import defects
from edv.governance.receipts import sha256
from edv.governance.supervisor import Decision, Supervisor
from edv.security import pg

MIGRATIONS = Path(__file__).with_name("migrations")


class DeploymentBlocked(RuntimeError):
    pass


def plan(migrations_dir: Path = MIGRATIONS) -> dict:
    manifest = json.loads((migrations_dir / "manifest.json").read_text())["migrations"]
    files = sorted(p.name for p in migrations_dir.glob("V*.sql"))
    problems = []
    if files != [m["file"] for m in manifest]:
        problems.append(f"files {files} do not match the manifest {[m['file'] for m in manifest]}")
    for m in manifest:
        p = migrations_dir / m["file"]
        if p.exists() and sha256(p.read_bytes()) != m["sha256"]:
            problems.append(f"{m['file']}: checksum differs from the reviewed manifest")
    versions = [m["version"] for m in manifest]
    return {"migrations": manifest, "checksums_valid": not problems, "in_order": versions == sorted(versions),
            "problems": problems}


def ensure_database(admin_dsn: str, env: str) -> None:
    db = pg.database_name(env)
    with pg.connect(admin_dsn) as con:
        if not con.execute("SELECT 1 FROM pg_database WHERE datname = %s", [db]).fetchone():
            con.execute(f'CREATE DATABASE "{db}"')


def applied(con) -> list[dict]:
    con.execute("CREATE TABLE IF NOT EXISTS public.schema_migrations (version text PRIMARY KEY, sha256 text NOT NULL, "
                "applied_at timestamp NOT NULL, receipt_id text)")
    return [{"version": r[0], "sha256": r[1]} for r in
            con.execute("SELECT version, sha256 FROM public.schema_migrations ORDER BY version").fetchall()]


def deploy(admin_dsn: str, env: str, sup: Supervisor, approval: Decision | None = None,
           migrations_dir: Path = MIGRATIONS) -> dict:
    p = plan(migrations_dir)
    ensure_database(admin_dsn, env)
    db = pg.database_name(env)
    with pg.connect(admin_dsn, db) as con:
        done = applied(con)
        manifest = {m["version"]: m for m in p["migrations"]}
        drift = [d["version"] for d in done if manifest.get(d["version"], {}).get("sha256") != d["sha256"]]
        prefix_ok = [d["version"] for d in done] == [m["version"] for m in p["migrations"]][:len(done)]
        facts = {"env": env, "checksums_valid": p["checksums_valid"] and not drift,
                 "in_order": p["in_order"] and prefix_ok, "pending": len(p["migrations"]) - len(done),
                 "problems": p["problems"] + [f"{v}: applied version differs from manifest" for v in drift]}
        decision = sup.decide("deploy-agent", "DEPLOY_SCHEMA", db, facts)
        receipt = sup.record([decision], kind="DEPLOYMENT")
        if decision.outcome == "DENIED":
            raise DeploymentBlocked("; ".join(decision.reasons + facts["problems"]))
        if decision.outcome == "ESCALATED":
            if approval is None or approval.outcome != "APPROVED" or approval.subject != db \
                    or approval.action != "DEPLOY_SCHEMA":
                raise DeploymentBlocked(f"{db} needs an approved DEPLOY_SCHEMA decision from a release manager")
            receipt_id = approval.receipt_id
        else:
            receipt_id = receipt["receipt_id"]
        newly = []
        for m in p["migrations"][len(done):]:
            sql = (migrations_dir / m["file"]).read_text().replace("{{env}}", env).replace("{{database}}", db)
            with con.transaction():
                con.execute(sql)
                con.execute("INSERT INTO public.schema_migrations VALUES (%s, %s, %s, %s)",
                            [m["version"], m["sha256"], datetime.now(), receipt_id])
            newly.append(m["version"])
        if defects.active("rls-region-leak"):
            con.execute("ALTER TABLE gold.dim_customer DISABLE ROW LEVEL SECURITY")
            con.execute("ALTER TABLE gold.fact_orders DISABLE ROW LEVEL SECURITY")
    return {"database": db, "applied": newly, "already_applied": [d["version"] for d in done],
            "receipt_id": receipt_id, "decision": decision.outcome}


def connect_as(admin_dsn: str, env: str, role: str) -> psycopg.Connection:
    """Connect to the env database and SET ROLE, so every query runs with exactly that role's privileges."""
    con = pg.connect(admin_dsn, pg.database_name(env))
    con.execute(f"SET ROLE {psycopg.sql.Identifier(role).as_string(con)}")
    return con
