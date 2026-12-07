"""Defect matrix: does the test suite catch realistic bugs?

For each seeded defect, the suite's tests of the expected kind run in a fresh process with ``EDV_DEFECT`` set (the
session fixture rebuilds the workspace under the defect). A defect counts as caught when at least one of those tests
fails. A suite that stays green while the product is wrong is not evidence of quality.
"""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404 - runs this project's own test suite
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from edv.defects import CATALOG

ROOT = Path(__file__).resolve().parents[2]


def _run_one(name: str, timeout: int) -> dict:
    spec = CATALOG[name]
    with tempfile.TemporaryDirectory(prefix=f"edv-defect-{name}-") as tmp:
        results = Path(tmp) / "results.json"
        env = dict(os.environ, EDV_DEFECT=name, EDV_RESULTS_FILE=str(results),
                   PYTHONPATH=str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""))
        env.pop("EDV_UPDATE_BASELINE", None)
        cmd = [sys.executable, "-m", "pytest", str(ROOT / "tests"), "-m", spec["caught_by"], "-q", "-p",
               "no:cacheprovider", "--basetemp", str(Path(tmp) / "pt")]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, cwd=ROOT)  # nosec B603
            tail = proc.stdout[-1500:]
        except subprocess.TimeoutExpired:
            return {"defect": name, **spec, "caught": False, "failing_tests": [], "ran": 0,
                    "note": f"timed out after {timeout}s"}
        data = json.loads(results.read_text()) if results.exists() else {"tests": []}
    failing = [t["nodeid"] for t in data["tests"] if t["outcome"] in ("failed", "error")]
    return {"defect": name, "layer": spec["layer"], "summary": spec["summary"], "caught_by": spec["caught_by"],
            "caught": bool(failing), "failing_tests": failing, "ran": len(data["tests"]),
            "note": "" if data["tests"] else tail}


def run_matrix(workspace: Path, only: list[str] | None = None, workers: int | None = None,
               timeout: int = 1800) -> dict:
    names = list(only or CATALOG)
    unknown = [n for n in names if n not in CATALOG]
    if unknown:
        raise KeyError(f"unknown defects {unknown}")
    workers = workers or int(os.environ.get("EDV_MATRIX_WORKERS", max(1, (os.cpu_count() or 2) // 2)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda n: _run_one(n, timeout), names))
    out = {"results": results, "caught": [r["defect"] for r in results if r["caught"]],
           "missed": [r["defect"] for r in results if not r["caught"]]}
    dest = Path(workspace) / "out"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "defect_matrix.json").write_text(json.dumps(out, indent=1))
    return out
