"""PostgreSQL connection helpers and a throwaway local cluster for tests and demos.

``EDV_PG_DSN`` points at an existing server with a superuser (use one process at a time: roles are server-wide). Without it,
``cluster()`` starts a temporary server from the local PostgreSQL binaries and removes it afterwards.
"""

from __future__ import annotations

import contextlib
import glob
import os
import shutil
import socket
import subprocess  # nosec B404 - runs the local PostgreSQL binaries only
import tempfile
import time

import psycopg


def _bindir() -> str | None:
    if shutil.which("pg_ctl"):
        return os.path.dirname(shutil.which("pg_ctl"))
    found = sorted(glob.glob("/usr/lib/postgresql/*/bin/pg_ctl"))
    return os.path.dirname(found[-1]) if found else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def available() -> bool:
    return bool(os.environ.get("EDV_PG_DSN")) or _bindir() is not None


@contextlib.contextmanager
def cluster():
    """Yield an admin connection string (libpq keyword form, database ``postgres``)."""
    dsn = os.environ.get("EDV_PG_DSN")
    if dsn:
        yield dsn
        return
    bindir = _bindir()
    if not bindir:
        raise RuntimeError("no PostgreSQL: set EDV_PG_DSN or install PostgreSQL 15+")
    tmp = tempfile.mkdtemp(prefix="edvpg-")
    os.chmod(tmp, 0o777)  # nosec B103 - throwaway directory the postgres user must write to
    port = _free_port()
    prefix = ["runuser", "-u", "postgres", "--"] if os.geteuid() == 0 else []
    data = os.path.join(tmp, "data")
    run = lambda *args: subprocess.run(prefix + list(args), check=True, capture_output=True)  # noqa: E731  # nosec B603
    run(f"{bindir}/initdb", "-D", data, "-A", "trust", "-U", "edv_admin")
    run(f"{bindir}/pg_ctl", "-D", data, "-o", f"-p {port} -k {tmp} -c listen_addresses=''", "-l",
        os.path.join(tmp, "log"), "-w", "start")
    try:
        yield f"host={tmp} port={port} user=edv_admin dbname=postgres"
    finally:
        with contextlib.suppress(Exception):
            run(f"{bindir}/pg_ctl", "-D", data, "-w", "-m", "fast", "stop")
        shutil.rmtree(tmp, ignore_errors=True)


def connect(dsn: str, dbname: str | None = None, autocommit: bool = True) -> psycopg.Connection:
    if dbname:
        dsn = " ".join(p for p in dsn.split() if not p.startswith("dbname=")) + f" dbname={dbname}"
    for attempt in range(20):
        try:
            return psycopg.connect(dsn, autocommit=autocommit)
        except psycopg.OperationalError:
            if attempt == 19:
                raise
            time.sleep(0.25)
    raise RuntimeError("unreachable")


def database_name(env: str) -> str:
    if env not in ("dev", "test", "prod"):
        raise ValueError(f"unknown environment {env}")
    return f"edv_{env}"
