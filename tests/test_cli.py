"""The command-line interface, as an operator would use it."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.system
SRC = str(Path(__file__).resolve().parents[1] / "src")


def edv(*args, env=None, cwd=None):
    e = dict(os.environ, PYTHONPATH=SRC, **(env or {}))
    e.pop("EDV_DEFECT", None) if not (env or {}).get("EDV_DEFECT") else None
    return subprocess.run([sys.executable, "-m", "edv.cli", *args], capture_output=True, text=True, env=e, cwd=cwd,
                          timeout=600)


@pytest.mark.req("ART-01")
def test_generate_writes_landing_files_and_truth(tmp_path):
    r = edv("generate", "--out", str(tmp_path / "w"))
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in (tmp_path / "w" / "landing").iterdir()) == ["crm", "ecom", "erp", "orders"]
    assert (tmp_path / "w" / "truth" / "record_entity.json").exists()


@pytest.mark.req("GOV-03")
def test_verify_checks_the_ledger(scratch):
    w, c = scratch
    c.close()
    r = edv("verify", "-w", str(w.root))
    assert r.returncode == 0 and json.loads(r.stdout)["ok"], r.stdout + r.stderr
    p = w.evidence / "receipts.jsonl"
    lines = p.read_text().splitlines()
    p.write_text("\n".join(lines[1:]) + "\n")
    assert edv("verify", "-w", str(w.root)).returncode == 1


@pytest.mark.req("GOV-04")
def test_release_check_refuses_while_a_seeded_defect_is_on(scratch):
    w, c = scratch
    c.close()
    r = edv("release-check", "-w", str(w.root), env={"EDV_DEFECT": "zip-leading-zero"})
    assert r.returncode == 2 and "seeded defect" in r.stderr


@pytest.mark.req("GOV-04")
def test_release_check_is_not_ready_until_every_gate_has_evidence(scratch):
    """Without security, test and defect-matrix evidence, the gates that need them fail: the check exits 5."""
    w, c = scratch
    c.close()
    for f in ("security.json", "test_results.json", "defect_matrix.json"):
        (w.out / f).unlink(missing_ok=True)
    r = edv("release-check", "-w", str(w.root))
    assert r.returncode == 5, r.stdout[-2000:] + r.stderr[-2000:]
    assert "NOT READY" in r.stdout


@pytest.mark.req("MDM-10")
def test_steward_commands_enforce_roles(scratch):
    w, c = scratch
    task = c.execute("SELECT task_id FROM stewardship.task LIMIT 1").fetchall()[0][0]
    c.execute("UPDATE stewardship.task SET status = 'OPEN' WHERE task_id = ?", [task])
    c.close()
    r = edv("steward", "tasks", "-w", str(w.root))
    assert r.returncode == 0 and task in r.stdout
    r = edv("steward", "decide", "-w", str(w.root), "--task", task, "--decision", "MERGE", "--user", "dana.release")
    assert r.returncode != 0 and "may not MATCH_DECISION" in (r.stdout + r.stderr)
    r = edv("steward", "decide", "-w", str(w.root), "--task", task, "--decision", "MERGE", "--user", "ana.steward")
    assert r.returncode == 0, r.stderr
