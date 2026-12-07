"""Security validation against a live PostgreSQL serving database.

Each check reads the database's real state (catalog grants, policies, data) and compares it with
config/access_matrix.yaml or a stated rule. Nothing here trusts the migration files.
"""

from __future__ import annotations

import re

import psycopg

from edv.pipeline.warehouse import load_config
from edv.security import deploy, pg

OBJECTS = ["gold.dim_customer", "gold.fact_orders", "audit.publication", "security.region_access"]
PRIVS = ["SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"]


def expected_matrix(env: str) -> dict:
    m = load_config("access_matrix.yaml")
    return {role.replace("{env}", env): grants for role, grants in m["roles"].items()}


def actual_grants(con, role: str) -> dict:
    out: dict = {}
    for obj in OBJECTS:
        schema, table = obj.split(".")
        exists = con.execute("SELECT to_regclass(%s)", [obj]).fetchone()[0]
        if not exists:
            continue
        table_privs = [p for p in PRIVS if con.execute("SELECT has_table_privilege(%s, %s, %s)",
                                                       [role, obj, p]).fetchone()[0]]
        cols = [r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position", [schema, table]).fetchall()]
        if "SELECT" in table_privs:
            pass
        else:
            sel_cols = [c for c in cols if con.execute("SELECT has_column_privilege(%s, %s, %s, 'SELECT')",
                                                       [role, obj, c]).fetchone()[0]]
            if sel_cols:
                out[obj] = {"SELECT": sel_cols}
                table_privs = [p for p in table_privs if p != "SELECT"]
                if table_privs:
                    out[obj]["_table"] = table_privs
                continue
        if table_privs:
            out[obj] = table_privs
    return out


def _normalise(g):
    if isinstance(g, list):
        return {"table": sorted(g)}
    return {"columns": sorted(g["SELECT"]), "table": sorted(g.get("_table", []))}


def access_matrix(admin_dsn: str, env: str) -> dict:
    exp = expected_matrix(env)
    diffs = []
    with pg.connect(admin_dsn, pg.database_name(env)) as con:
        for role, grants in exp.items():
            act = actual_grants(con, role)
            for obj in sorted(set(grants) | set(act)):
                e = _normalise(grants[obj]) if obj in grants else None
                a = _normalise(act[obj]) if obj in act else None
                if e != a:
                    diffs.append({"role": role, "object": obj, "expected": e, "actual": a})
        # no other role (apart from superusers and owners) may read gold
        others = [r[0] for r in con.execute(
            "SELECT rolname FROM pg_roles WHERE NOT rolsuper AND left(rolname, 3) <> 'pg_' "
            "AND has_table_privilege(oid, 'gold.dim_customer', 'SELECT')").fetchall()]
        extra = sorted(set(others) - set(exp))
        if extra:
            diffs.append({"role": ",".join(extra), "object": "gold.dim_customer", "expected": None,
                          "actual": "SELECT via unexpected role"})
    return {"env": env, "roles_checked": len(exp), "differences": diffs, "ok": not diffs}


def pii_column_denied(admin_dsn: str, env: str, role: str) -> dict:
    """Try to read each PII column as ``role``; every attempt must be refused by the database."""
    pii = load_config("access_matrix.yaml")["pii_columns"]
    results = {}
    for col in pii:
        with deploy.connect_as(admin_dsn, env, role) as con:
            try:
                con.execute(f"SELECT {col} FROM gold.dim_customer LIMIT 1").fetchall()
                results[col] = "READABLE"
            except psycopg.errors.InsufficientPrivilege:
                results[col] = "DENIED"
    return {"role": role, "columns": results, "ok": all(v == "DENIED" for v in results.values())}


def row_level_security(admin_dsn: str, env: str) -> dict:
    rls = load_config("access_matrix.yaml")["row_level_security"]
    with pg.connect(admin_dsn, pg.database_name(env)) as admin:
        by_region = dict(admin.execute("SELECT region, count(*) FROM gold.dim_customer GROUP BY 1").fetchall())
        fact_by_region = dict(admin.execute(
            "SELECT d.region, count(*) FROM gold.fact_orders f JOIN gold.dim_customer d USING (customer_sk) "
            "GROUP BY 1").fetchall())
        enabled = dict(admin.execute("SELECT relname, relrowsecurity FROM pg_class WHERE relname IN "
                                     "('dim_customer', 'fact_orders')").fetchall())
    out = {"rls_enabled": enabled, "roles": {}}
    ok = all(enabled.values())
    for role, regions in rls.items():
        with deploy.connect_as(admin_dsn, env, role) as con:
            seen = dict(con.execute("SELECT region, count(*) FROM gold.dim_customer GROUP BY 1").fetchall())
            facts = con.execute("SELECT count(*) FROM gold.fact_orders").fetchone()[0]
        want = by_region if regions == "all" else {r: by_region.get(r, 0) for r in regions}
        want_facts = sum(fact_by_region.values()) if regions == "all" else sum(fact_by_region.get(r, 0) for r in regions)
        role_ok = seen == want and facts == want_facts
        out["roles"][role] = {"regions_visible": seen, "expected": want, "fact_rows": facts,
                              "expected_fact_rows": want_facts, "ok": role_ok}
        ok = ok and role_ok
    out["ok"] = ok
    return out


def environment_separation(admin_dsn: str) -> dict:
    allowed = load_config("access_matrix.yaml")["database_connect"]
    problems = []
    with pg.connect(admin_dsn) as con:
        for env, roles in allowed.items():
            db = pg.database_name(env)
            if not con.execute("SELECT 1 FROM pg_database WHERE datname = %s", [db]).fetchone():
                continue
            can = {r[0] for r in con.execute(
                "SELECT rolname FROM pg_roles WHERE NOT rolsuper AND left(rolname, 3) <> 'pg_' "
                "AND has_database_privilege(oid, %s, 'CONNECT')", [db]).fetchall()}
            if can != set(roles):
                problems.append({"database": db, "unexpected": sorted(can - set(roles)),
                                 "missing": sorted(set(roles) - can)})
            public = con.execute("SELECT datacl::text FROM pg_database WHERE datname = %s", [db]).fetchone()[0]
            if public and re.search(r"(^|[{,])=[^/]*c", public):
                problems.append({"database": db, "issue": "PUBLIC can connect"})
    return {"problems": problems, "ok": not problems}


PII_PATTERNS = {
    "email_real_domain": r"@example\.(com|org|net)$",
    "phone_not_555": r"^\+1(?!555)",
    "ssn_digits": r"^[0-9]{4}$",
}


def nonprod_pii_scan(admin_dsn: str, env: str = "dev") -> dict:
    """Scan a non-production database for anything that looks like real PII, and for any production value."""
    findings = {}
    with pg.connect(admin_dsn, pg.database_name(env)) as con:
        for name, pattern in PII_PATTERNS.items():
            col = {"email_real_domain": "email", "phone_not_555": "phone", "ssn_digits": "ssn_last4"}[name]
            findings[name] = con.execute(f"SELECT count(*) FROM gold.dim_customer WHERE customer_sk <> -1 AND "
                                         f"{col} ~ %s", [pattern]).fetchone()[0]
        dev_values = {r[0] for r in con.execute("SELECT email FROM gold.dim_customer WHERE email IS NOT NULL")}
        names = con.execute("SELECT count(*) FROM gold.dim_customer WHERE customer_sk <> -1 AND first_name <> 'Person'"
                            ).fetchone()[0]
        dobs = con.execute("SELECT count(*) FROM gold.dim_customer WHERE dob IS NOT NULL AND "
                           "(extract(month FROM dob) <> 1 OR extract(day FROM dob) <> 1)").fetchone()[0]
    findings["unmasked_first_names"] = names
    findings["full_dates_of_birth"] = dobs
    overlap = 0
    with pg.connect(admin_dsn) as con:
        if con.execute("SELECT 1 FROM pg_database WHERE datname = 'edv_prod'").fetchone():
            with pg.connect(admin_dsn, "edv_prod") as prod:
                prod_values = {r[0] for r in prod.execute("SELECT email FROM gold.dim_customer WHERE email IS NOT NULL")}
                overlap = len(dev_values & prod_values)
    findings["production_emails_in_nonprod"] = overlap
    return {"env": env, "findings": findings, "ok": not any(findings.values())}
