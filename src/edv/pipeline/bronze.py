"""Bronze: land source files as-is (all text), with load tracking, file checksums, rejects and a watermark."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path

from edv import defects
from edv.pipeline.warehouse import bulk_insert, sha256_file
from edv.synth import ORDER_COLUMNS, SOURCE_COLUMNS

KEYS = {"crm": "crm_id", "erp": "erp_cust_no", "ecom": "ecom_user_id", "orders": "order_id"}
SOURCES = ("crm", "erp", "ecom", "orders")


class AlreadyLoaded(RuntimeError):
    pass


class SchemaDrift(RuntimeError):
    pass


def _ensure_table(con, source: str):
    cols = ORDER_COLUMNS if source == "orders" else SOURCE_COLUMNS[source]
    col_sql = ", ".join(f"{c} VARCHAR" for c in cols)
    con.execute(f"CREATE TABLE IF NOT EXISTS bronze.{source} ({col_sql}, _batch_id INTEGER, _source_file VARCHAR, "
                "_row_num INTEGER, _row_sha256 VARCHAR, _ingested_at TIMESTAMP)")
    return cols


def load_batch(con, landing: Path, batch: int, run_id: str, force: bool = False) -> dict:
    """Load every source's file for a batch. Idempotent per (source, batch): re-running replaces, never duplicates."""
    out = {}
    for source in SOURCES:
        path = landing / source / f"batch_{batch:03d}.csv"
        if not path.exists():
            continue
        digest = sha256_file(path)
        wm = con.execute("SELECT last_batch FROM audit.watermark WHERE source = ?", [source]).fetchone()
        if wm and wm[0] >= batch and not force and not defects.active("incremental-double-load"):
            raise AlreadyLoaded(f"{source} batch {batch} already loaded (watermark {wm[0]}); use --force to replace")
        cols = _ensure_table(con, source)
        text = path.read_text()
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames != cols:
            raise SchemaDrift(f"{source}: expected columns {cols}, file has {reader.fieldnames}")
        if not defects.active("incremental-double-load"):
            con.execute(f"DELETE FROM bronze.{source} WHERE _batch_id = ?", [batch])
            con.execute("DELETE FROM bronze.rejects WHERE source = ? AND batch_id = ?", [source, batch])
        good, rejects, seen = [], [], set()
        now = datetime.now()
        for i, row in enumerate(reader, start=2):  # line 1 is the header
            key = (row.get(KEYS[source]) or "").strip()
            raw = ",".join(row.get(c) or "" for c in cols)
            if not key:
                rejects.append([run_id, batch, source, i, "missing business key", raw])
            elif key in seen:
                rejects.append([run_id, batch, source, i, "duplicate business key in file", raw])
            else:
                seen.add(key)
                good.append([row.get(c) for c in cols] + [batch, path.name, i, _row_hash(raw), now])
        bulk_insert(con, f"bronze.{source}", good)
        bulk_insert(con, "bronze.rejects", rejects)
        n_in = len(good) + len(rejects)
        con.execute("INSERT INTO audit.load_log VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [run_id, batch, source, str(path.name), digest, n_in, len(good), len(rejects), "LOADED", now])
        con.execute("INSERT OR REPLACE INTO audit.watermark VALUES (?,?,?,?)", [source, batch, digest, now])
        out[source] = {"rows_in": n_in, "loaded": len(good), "rejected": len(rejects), "sha256": digest}
    return out


def _row_hash(raw: str) -> str:
    import hashlib

    return hashlib.sha256(raw.encode()).hexdigest()
