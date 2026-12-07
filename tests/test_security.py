"""RBAC, least privilege, PII protection, row-level security, environment separation, deployment controls and
non-production data handling, tested against a real PostgreSQL server."""

import shutil

import psycopg
import pytest

from edv.governance.supervisor import NotAuthorised, Supervisor
from edv.security import checks, deploy, pg, serving

pytestmark = [pytest.mark.security, pytest.mark.postgres]


@pytest.mark.req("SEC-01", "SEC-02")
@pytest.mark.parametrize("env", ["dev", "prod"])
def test_grants_match_the_approved_access_matrix_exactly(pgdsn, env):
    res = checks.access_matrix(pgdsn, env)
    assert res["ok"], res


@pytest.mark.req("SEC-02")
def test_read_roles_cannot_write(pgdsn):
    for role in ("edv_bi_reader", "edv_analyst_east", "edv_steward", "edv_auditor"):
        with deploy.connect_as(pgdsn, "prod", role) as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("DELETE FROM gold.fact_orders")


@pytest.mark.req("SEC-02")
def test_auditor_sees_publications_only(pgdsn):
    with deploy.connect_as(pgdsn, "prod", "edv_auditor") as c:
        assert c.execute("SELECT count(*) FROM audit.publication").fetchone()[0] > 0
    with deploy.connect_as(pgdsn, "prod", "edv_auditor") as c, pytest.raises(psycopg.errors.InsufficientPrivilege):
        c.execute("SELECT count(*) FROM gold.fact_orders")


@pytest.mark.req("SEC-03")
@pytest.mark.parametrize("role", ["edv_bi_reader", "edv_analyst_east", "edv_analyst_west"])
def test_pii_columns_are_refused_to_reporting_roles(pgdsn, role):
    res = checks.pii_column_denied(pgdsn, "prod", role)
    assert res["ok"], res


@pytest.mark.req("SEC-01")
def test_stewards_can_read_pii_in_production(pgdsn):
    with deploy.connect_as(pgdsn, "prod", "edv_steward") as c:
        assert c.execute("SELECT count(email) FROM gold.dim_customer").fetchone()[0] > 0


@pytest.mark.req("SEC-03")
def test_row_level_security_limits_analysts_to_their_region(pgdsn):
    res = checks.row_level_security(pgdsn, "prod")
    assert res["ok"], res
    assert set(res["roles"]["edv_analyst_east"]["regions_visible"]) == {"East"}


@pytest.mark.req("SEC-04")
def test_environments_are_separated(pgdsn):
    res = checks.environment_separation(pgdsn)
    assert res["ok"], res
    with pg.connect(pgdsn) as c:
        assert c.execute("SELECT has_database_privilege('edv_etl_prod', 'edv_dev', 'CONNECT')").fetchone()[0] is False
        assert c.execute("SELECT has_database_privilege('edv_etl_dev', 'edv_prod', 'CONNECT')").fetchone()[0] is False


@pytest.mark.req("SEC-06")
def test_non_production_holds_no_real_pii(pgdsn):
    res = checks.nonprod_pii_scan(pgdsn, "dev")
    assert res["ok"], res["findings"]


@pytest.mark.req("SEC-06")
def test_masking_is_deterministic_so_joins_still_work(con):
    rows = con.execute("SELECT * FROM gold.dim_customer WHERE customer_sk > 0 ORDER BY customer_sk LIMIT 5")
    cols = [d[0] for d in rows.description]
    for r in (dict(zip(cols, x, strict=True)) for x in rows.fetchall()):
        a, b = serving.mask_row(r, "dev"), serving.mask_row(r, "dev")
        assert a == b and a["email"] != r["email"] and a["email"].endswith("@example.invalid")
        assert a["golden_id"] == r["golden_id"] and a["region"] == r["region"]
        assert serving.mask_row(r, "prod") == r


@pytest.mark.req("SEC-06")
def test_non_production_row_counts_match_production(pgdsn):
    counts = {}
    for env in ("dev", "prod"):
        with pg.connect(pgdsn, pg.database_name(env)) as c:
            counts[env] = (c.execute("SELECT count(*) FROM gold.dim_customer").fetchone()[0],
                           c.execute("SELECT count(*), sum(amount) FROM gold.fact_orders").fetchone())
    assert counts["dev"] == counts["prod"]


@pytest.mark.req("SEC-05", "GOV-01")
def test_production_deploy_needs_a_release_manager(pgdsn, ws, con):
    sup = Supervisor(ws, con)
    with pytest.raises(deploy.DeploymentBlocked, match="release manager"):
        deploy.deploy(pgdsn, "prod", sup)
    req = sup.decide("deploy-agent", "DEPLOY_SCHEMA", "edv_prod",
                     {"env": "prod", "checksums_valid": True, "in_order": True})
    assert req.outcome == "ESCALATED"
    for user in ("ana.steward", "carla.lead", "nobody"):
        with pytest.raises(NotAuthorised):
            sup.approve_escalation(req, user)


@pytest.mark.req("SEC-05", "GOV-02")
def test_applied_migrations_carry_the_approval_receipt(pgdsn):
    with pg.connect(pgdsn, "edv_prod") as c:
        rows = c.execute("SELECT version, receipt_id FROM public.schema_migrations ORDER BY version").fetchall()
    assert [r[0] for r in rows] == [m["version"] for m in deploy.plan()["migrations"]]
    assert all(r[1] for r in rows)


@pytest.mark.req("SEC-05")
def test_redeploy_is_idempotent(pgdsn, ws, con):
    out = deploy.deploy(pgdsn, "dev", Supervisor(ws, con))
    assert out["applied"] == [] and len(out["already_applied"]) == len(deploy.plan()["migrations"])


@pytest.mark.req("SEC-05")
def test_an_edited_migration_blocks_deployment(pgdsn, ws, con, tmp_path):
    mig = tmp_path / "migrations"
    shutil.copytree(deploy.MIGRATIONS, mig)
    f = mig / "V003__roles_grants.sql"
    f.write_text(f.read_text() + "\nGRANT SELECT ON ALL TABLES IN SCHEMA gold TO PUBLIC;\n")
    assert not deploy.plan(mig)["checksums_valid"]
    with pytest.raises(deploy.DeploymentBlocked, match="checksum"):
        deploy.deploy(pgdsn, "dev", Supervisor(ws, con), migrations_dir=mig)


@pytest.mark.req("SEC-05")
def test_migrations_out_of_order_are_refused(tmp_path):
    mig = tmp_path / "migrations"
    shutil.copytree(deploy.MIGRATIONS, mig)
    import json

    m = json.loads((mig / "manifest.json").read_text())
    m["migrations"][0], m["migrations"][1] = m["migrations"][1], m["migrations"][0]
    (mig / "manifest.json").write_text(json.dumps(m))
    p = deploy.plan(mig)
    assert not p["in_order"] or not p["checksums_valid"]
