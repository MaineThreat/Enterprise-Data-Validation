"""Lineage validation: every published table traces back to a landing file through recorded steps."""

from __future__ import annotations

from collections import defaultdict

REQUIRED_STEPS = ["bronze", "silver", "mdm", "gold", "publish"]


def check(con, run_id: str | None = None) -> dict:
    if run_id is None:
        row = con.execute("SELECT run_id FROM audit.run WHERE status = 'SUCCEEDED' ORDER BY started_at DESC "
                          "LIMIT 1").fetchall()
        if not row:
            return {"ok": False, "reason": "no successful run"}
        run_id = row[0][0]
    recs = con.execute("SELECT step, target, sources, transform_ref FROM audit.lineage WHERE run_id = ?",
                       [run_id]).fetchall()
    steps = {r[0] for r in recs}
    batch = con.execute("SELECT batch_id FROM audit.run WHERE run_id = ?", [run_id]).fetchall()[0][0]
    # steps that ran in an earlier run of the same batch (a resumed run skips them) still count
    earlier = {r[0] for r in con.execute(
        "SELECT DISTINCT l.step FROM audit.lineage l JOIN audit.run r USING (run_id) WHERE r.batch_id = ?",
        [batch]).fetchall()}
    upstream = defaultdict(set)
    for _, target, sources, _ in con.execute("SELECT * FROM (SELECT step, target, sources, transform_ref FROM "
                                             "audit.lineage)").fetchall():
        for s in sources.split(","):
            upstream[target].add(s.strip())

    def reaches_landing(node, seen=()):
        if node.startswith("landing/"):
            return True
        if node in seen:
            return False
        return any(reaches_landing(u, (*seen, node)) for u in upstream.get(node, ()))

    published = ["gold.fact_orders", "gold.dim_customer"]
    traced = {t: reaches_landing(t) for t in published}
    missing = [s for s in REQUIRED_STEPS if s not in steps | earlier]
    unversioned = [r[1] for r in recs if r[3].startswith("config/") and "@" not in r[3]]
    return {"run_id": run_id, "steps_recorded": sorted(steps | earlier), "missing_steps": missing,
            "published_tables_traced_to_landing": traced, "unversioned_transforms": unversioned,
            "ok": not missing and all(traced.values()) and not unversioned}
