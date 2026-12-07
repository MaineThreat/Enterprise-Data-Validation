"""The workspace: one DuckDB warehouse (bronze, silver, mdm, stewardship, gold, audit, governance schemas) plus files."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd
import yaml

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

DDL = """
CREATE SCHEMA IF NOT EXISTS bronze; CREATE SCHEMA IF NOT EXISTS silver; CREATE SCHEMA IF NOT EXISTS mdm;
CREATE SCHEMA IF NOT EXISTS stewardship; CREATE SCHEMA IF NOT EXISTS gold; CREATE SCHEMA IF NOT EXISTS audit;
CREATE SCHEMA IF NOT EXISTS governance;

CREATE TABLE IF NOT EXISTS audit.run (run_id VARCHAR PRIMARY KEY, batch_id INTEGER, mode VARCHAR, status VARCHAR,
  started_at TIMESTAMP, finished_at TIMESTAMP, resumed_from VARCHAR);
CREATE TABLE IF NOT EXISTS audit.checkpoint (run_id VARCHAR, step VARCHAR, status VARCHAR, rows_out BIGINT,
  ts TIMESTAMP, PRIMARY KEY (run_id, step));
CREATE TABLE IF NOT EXISTS audit.load_log (run_id VARCHAR, batch_id INTEGER, source VARCHAR, file VARCHAR,
  file_sha256 VARCHAR, rows_in BIGINT, rows_loaded BIGINT, rows_rejected BIGINT, status VARCHAR, ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS audit.watermark (source VARCHAR PRIMARY KEY, last_batch INTEGER, file_sha256 VARCHAR,
  ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS audit.lineage (run_id VARCHAR, step VARCHAR, target VARCHAR, sources VARCHAR,
  transform_ref VARCHAR, rows_out BIGINT, ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS audit.publication (run_id VARCHAR, batch_id INTEGER, target VARCHAR, row_count BIGINT,
  control_amount DECIMAL(18,2), receipt_id VARCHAR, status VARCHAR, ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS bronze.rejects (run_id VARCHAR, batch_id INTEGER, source VARCHAR, row_num INTEGER,
  reason VARCHAR, raw VARCHAR);

CREATE TABLE IF NOT EXISTS silver.customer (source VARCHAR, source_key VARCHAR, first_name VARCHAR,
  last_name VARCHAR, dob DATE, email VARCHAR, phone VARCHAR, address_line VARCHAR, city VARCHAR, state VARCHAR,
  postal_code VARCHAR, ssn_last4 VARCHAR, updated_at TIMESTAMP, batch_id INTEGER, PRIMARY KEY (source, source_key));
CREATE TABLE IF NOT EXISTS silver.customer_keys_tmp (c0 VARCHAR, c1 VARCHAR);
CREATE TABLE IF NOT EXISTS silver.orders (order_id VARCHAR, source VARCHAR, customer_key VARCHAR, order_date DATE,
  amount DECIMAL(12,2), status VARCHAR, batch_id INTEGER);
CREATE TABLE IF NOT EXISTS silver.dq_exception (run_id VARCHAR, batch_id INTEGER, entity VARCHAR, record_key VARCHAR,
  rule_id VARCHAR, column_name VARCHAR, value VARCHAR, ts TIMESTAMP);

CREATE TABLE IF NOT EXISTS mdm.match_pair (rec_a VARCHAR, rec_b VARCHAR, confidence DOUBLE, rule_id VARCHAR,
  band VARCHAR, features VARCHAR, run_id VARCHAR);
CREATE SEQUENCE IF NOT EXISTS mdm.golden_seq START 1;
CREATE TABLE IF NOT EXISTS mdm.xref (source VARCHAR, source_key VARCHAR, golden_id VARCHAR, match_rule VARCHAR,
  confidence DOUBLE, assigned_by VARCHAR, active BOOLEAN, valid_from TIMESTAMP, valid_to TIMESTAMP, run_id VARCHAR);
CREATE TABLE IF NOT EXISTS mdm.golden (golden_id VARCHAR, version INTEGER, first_name VARCHAR, last_name VARCHAR,
  dob DATE, email VARCHAR, phone VARCHAR, address_line VARCHAR, city VARCHAR, state VARCHAR, postal_code VARCHAR,
  ssn_last4 VARCHAR, member_count INTEGER, provenance VARCHAR, attr_hash VARCHAR, is_current BOOLEAN,
  valid_from TIMESTAMP, valid_to TIMESTAMP, status VARCHAR, run_id VARCHAR);
CREATE TABLE IF NOT EXISTS mdm.audit_history (event_id VARCHAR, ts TIMESTAMP, actor VARCHAR, action VARCHAR,
  golden_id VARCHAR, record_key VARCHAR, details VARCHAR, receipt_id VARCHAR);

CREATE TABLE IF NOT EXISTS stewardship.task (task_id VARCHAR PRIMARY KEY, task_type VARCHAR, rec_a VARCHAR,
  rec_b VARCHAR, confidence DOUBLE, rule_id VARCHAR, status VARCHAR, created_at TIMESTAMP, decided_by VARCHAR,
  decision VARCHAR, decided_at TIMESTAMP, receipt_id VARCHAR);
CREATE TABLE IF NOT EXISTS stewardship.match_decision (rec_a VARCHAR, rec_b VARCHAR, decision VARCHAR,
  decided_by VARCHAR, receipt_id VARCHAR, ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS stewardship.change_request (request_id VARCHAR PRIMARY KEY, kind VARCHAR,
  record_key VARCHAR, golden_id VARCHAR, attribute VARCHAR, value VARCHAR, reason VARCHAR, requested_by VARCHAR,
  status VARCHAR, approved_by VARCHAR, receipt_id VARCHAR, created_at TIMESTAMP, decided_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS stewardship.override (golden_id VARCHAR, attribute VARCHAR, value VARCHAR,
  request_id VARCHAR, active BOOLEAN, ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS stewardship.unmerge (record_key VARCHAR, request_id VARCHAR, ts TIMESTAMP);

CREATE TABLE IF NOT EXISTS gold.dim_customer (customer_sk INTEGER, golden_id VARCHAR, version INTEGER,
  first_name VARCHAR, last_name VARCHAR, dob DATE, email VARCHAR, phone VARCHAR, city VARCHAR, state VARCHAR,
  postal_code VARCHAR, region VARCHAR, ssn_last4 VARCHAR, is_current BOOLEAN, valid_from TIMESTAMP,
  valid_to TIMESTAMP);
CREATE TABLE IF NOT EXISTS gold.fact_orders (order_id VARCHAR, customer_sk INTEGER, golden_id VARCHAR,
  order_date DATE, amount DECIMAL(12,2), status VARCHAR, source VARCHAR, batch_id INTEGER);

CREATE TABLE IF NOT EXISTS governance.decision (decision_id VARCHAR, ts TIMESTAMP, actor VARCHAR, action VARCHAR,
  subject VARCHAR, outcome VARCHAR, reasons VARCHAR, facts VARCHAR, receipt_id VARCHAR, run_id VARCHAR);
"""


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_config(name: str) -> dict:
    return yaml.safe_load((CONFIG_DIR / name).read_text())


@dataclass
class Workspace:
    root: Path

    def __post_init__(self):
        self.root = Path(self.root)
        self.root.mkdir(parents=True, exist_ok=True)

    @property
    def db_path(self) -> Path:
        return self.root / "warehouse.duckdb"

    @property
    def landing(self) -> Path:
        return self.root / "landing"

    @property
    def evidence(self) -> Path:
        p = self.root / "evidence"
        p.mkdir(exist_ok=True)
        return p

    @property
    def out(self) -> Path:
        p = self.root / "out"
        p.mkdir(exist_ok=True)
        return p

    def connect(self, read_only: bool = False) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(str(self.db_path), read_only=read_only)
        if not read_only:
            con.execute(DDL)
        return con


def rows(con, sql: str, params=None) -> list[dict]:
    cur = con.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def bulk_insert(con, table: str, data: list[list]) -> int:
    """Insert many rows at once (row-by-row inserts are slow in DuckDB)."""
    if not data:
        return 0
    df = pd.DataFrame(data, columns=[f"c{i}" for i in range(len(data[0]))], dtype=object)
    con.complete()  # DuckDB 2 refuses new work while a fetchone() result is still open
    con.register("_bulk_rows", df)
    try:
        con.execute(f"INSERT INTO {table} SELECT * FROM _bulk_rows")
    finally:
        con.unregister("_bulk_rows")
    return len(data)
