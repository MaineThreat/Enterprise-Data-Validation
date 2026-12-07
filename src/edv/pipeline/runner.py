"""Orchestration: steps, checkpoints, restart from the failed step, lineage."""

from __future__ import annotations

import uuid
from datetime import datetime

from edv import defects
from edv.governance.supervisor import Supervisor
from edv.pipeline import bronze, gold, mdm, silver
from edv.pipeline.warehouse import CONFIG_DIR, Workspace, sha256_file

STEPS = ["bronze", "silver", "mdm", "gold", "publish"]
LINEAGE = {
    "bronze": [("bronze.crm", "landing/crm"), ("bronze.erp", "landing/erp"), ("bronze.ecom", "landing/ecom"),
               ("bronze.orders", "landing/orders")],
    "silver": [("silver.customer", "bronze.crm,bronze.erp,bronze.ecom"), ("silver.orders", "bronze.orders")],
    "mdm": [("mdm.xref", "silver.customer,stewardship.match_decision,stewardship.unmerge"),
            ("mdm.golden", "silver.customer,mdm.xref,stewardship.override")],
    "gold": [("gold.dim_customer", "mdm.golden"), ("gold.fact_orders", "silver.orders,mdm.xref,gold.dim_customer")],
    "publish": [("audit.publication", "gold.fact_orders,gold.dim_customer")],
}
TRANSFORM_REF = {"bronze": "edv.pipeline.bronze", "silver": "config/sttm.yaml", "mdm": "config/mdm.yaml",
                 "gold": "edv.pipeline.gold", "publish": "config/authority.yaml"}


class RunFailed(RuntimeError):
    def __init__(self, run_id: str, step: str, cause: Exception):
        super().__init__(f"run {run_id} failed at {step}: {cause}")
        self.run_id, self.step, self.cause = run_id, step, cause


def run(ws: Workspace, batch: int, *, resume: str | None = None, fail_at: str | None = None, env: str = "dev",
        force: bool = False, con=None, steps: tuple[str, ...] | None = None) -> dict:
    """Run a batch. ``steps=("mdm", "gold", "publish")`` re-applies stewardship decisions without new data."""
    own = con is None
    con = con or ws.connect()
    try:
        return _run(ws, con, batch, resume, fail_at, env, force, steps)
    finally:
        if own:
            con.close()


def _run(ws, con, batch, resume, fail_at, env, force, only_steps=None) -> dict:
    sup = Supervisor(ws, con)
    now = datetime.now()
    if resume:
        row = con.execute("SELECT batch_id, status FROM audit.run WHERE run_id = ?", [resume]).fetchone()
        if not row:
            raise ValueError(f"no run {resume}")
        if row[1] == "SUCCEEDED":
            raise ValueError(f"run {resume} already succeeded; nothing to resume")
        run_id, batch = resume, row[0]
        done = {r[0] for r in con.execute("SELECT step FROM audit.checkpoint WHERE run_id = ? AND status IN "
                                          "('DONE', 'SKIPPED')", [run_id]).fetchall()}
        con.execute("UPDATE audit.run SET status = 'RUNNING', resumed_from = ? WHERE run_id = ?",
                    [",".join(sorted(done)) or "start", run_id])
    else:
        run_id = f"RUN-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
        done = set()
        mode = "STEWARDSHIP" if only_steps else ("INCREMENTAL" if batch > 1 else "HISTORICAL")
        con.execute("INSERT INTO audit.run VALUES (?,?,?,'RUNNING',?,NULL,NULL)", [run_id, batch, mode, now])
        if only_steps:
            done = {s for s in STEPS if s not in only_steps}
            for step in sorted(done):  # recorded so that a resumed stewardship run skips them too
                con.execute("INSERT INTO audit.checkpoint VALUES (?,?,'SKIPPED',NULL,?)", [run_id, step, now])
    results: dict = {"run_id": run_id, "batch": batch, "skipped_steps": sorted(done)}
    for step in STEPS:
        if step in done:
            continue
        try:
            if fail_at == step and step != "silver":
                raise silver.SimulatedFailure(f"simulated failure before {step}")
            if step == "bronze":
                out = bronze.load_batch(con, ws.landing, batch, run_id, force=force)
            elif step == "silver":
                out = silver.build(con, batch, run_id, fail_after_partial=(fail_at == "silver"))
            elif step == "mdm":
                out = mdm.run(con, sup, run_id)
            elif step == "gold":
                out = gold.build(con)
            else:
                # a resumed or stewardship run relies on steps recorded by earlier runs of the same batch
                steps_with_lineage = {r[0] for r in con.execute(
                    "SELECT DISTINCT l.step FROM audit.lineage l JOIN audit.run r USING (run_id) "
                    "WHERE r.batch_id = ?", [batch]).fetchall()}
                out = gold.publish(con, sup, run_id, batch, env, steps_with_lineage)
        except Exception as exc:
            con.execute("INSERT OR REPLACE INTO audit.checkpoint VALUES (?,?,'FAILED',NULL,?)",
                        [run_id, step, datetime.now()])
            con.execute("UPDATE audit.run SET status = 'FAILED', finished_at = ? WHERE run_id = ?",
                        [datetime.now(), run_id])
            raise RunFailed(run_id, step, exc) from exc
        _lineage(con, run_id, step)
        con.execute("INSERT OR REPLACE INTO audit.checkpoint VALUES (?,?,'DONE',?,?)",
                    [run_id, step, _rows_out(out), datetime.now()])
        results[step] = out
    con.execute("UPDATE audit.run SET status = 'SUCCEEDED', finished_at = ? WHERE run_id = ?",
                [datetime.now(), run_id])
    return results


def _rows_out(out: dict) -> int:
    for k in ("fact_rows", "golden_records", "customers"):
        if k in out:
            return int(out[k])
    return int(sum(v.get("loaded", 0) for v in out.values() if isinstance(v, dict)))


def _lineage(con, run_id: str, step: str):
    if step == "mdm" and defects.active("lineage-missing-step"):
        return
    ref = TRANSFORM_REF[step]
    if ref.startswith("config/"):
        ref = f"{ref}@{sha256_file(CONFIG_DIR / ref.split('/', 1)[1])[:12]}"
    for target, sources in LINEAGE[step]:
        n = con.execute(f"SELECT count(*) FROM {target}").fetchone()[0]
        con.execute("INSERT INTO audit.lineage VALUES (?,?,?,?,?,?,?)",
                    [run_id, step, target, sources, ref, n, datetime.now()])
