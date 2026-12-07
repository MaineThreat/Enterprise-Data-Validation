"""Publish Gold to the serving database. Non-production environments receive masked PII only.

Masking is deterministic (the same person gets the same token every time, so joins and counts still work) and
one-way (SHA-256 with a per-environment salt). Names, e-mail, phone, date of birth and SSN digits never leave
production.
"""

from __future__ import annotations

import hashlib
import os
from datetime import date

from edv import defects
from edv.pipeline.warehouse import rows
from edv.security import deploy, pg

PII = ("first_name", "last_name", "dob", "email", "phone", "ssn_last4")
DIM_COLS = ["customer_sk", "golden_id", "version", "first_name", "last_name", "dob", "email", "phone", "city", "state",
            "postal_code", "region", "ssn_last4", "is_current", "valid_from", "valid_to"]
FACT_COLS = ["order_id", "customer_sk", "golden_id", "order_date", "amount", "status", "source", "batch_id"]


def _token(value: str, salt: str, n: int = 10) -> str:
    return hashlib.sha256(f"{salt}|{value}".encode()).hexdigest()[:n]


def mask_row(r: dict, env: str) -> dict:
    if env == "prod" or defects.active("nonprod-pii-unmasked"):
        return r
    salt = os.environ.get("EDV_MASK_SALT", f"edv-{env}-masking")
    m = dict(r)
    if r["customer_sk"] == -1:
        return m
    key = r["golden_id"]
    m["first_name"] = "Person"
    m["last_name"] = _token(key, salt, 8).upper()
    m["email"] = f"user-{_token(key, salt)}@example.invalid"
    m["phone"] = "+1555" + str(int(_token(key, salt, 8), 16))[-7:].rjust(7, "0")
    m["dob"] = date(r["dob"].year, 1, 1) if r.get("dob") else None
    m["ssn_last4"] = None
    return m


def publish(duck, admin_dsn: str, env: str) -> dict:
    """Load Gold into the env database as that environment's ETL role (proving the role can do exactly this)."""
    dim = [mask_row(r, env) for r in rows(duck, f"SELECT {', '.join(DIM_COLS)} FROM gold.dim_customer")]
    fact = rows(duck, f"SELECT {', '.join(FACT_COLS)} FROM gold.fact_orders")
    pub = rows(duck, "SELECT * FROM audit.publication")
    with deploy.connect_as(admin_dsn, env, f"edv_etl_{env}") as con:
        with con.transaction():
            con.execute("DELETE FROM gold.fact_orders")
            con.execute("DELETE FROM gold.dim_customer")
            con.execute("DELETE FROM audit.publication")
            # COPY is not allowed into tables with row-level security, so rows go in as batched INSERTs
            cur = con.cursor()
            cur.executemany(f"INSERT INTO gold.dim_customer ({', '.join(DIM_COLS)}) VALUES "
                            f"({', '.join(['%s'] * len(DIM_COLS))})", [[r[c] for c in DIM_COLS] for r in dim])
            cur.executemany(f"INSERT INTO gold.fact_orders ({', '.join(FACT_COLS)}) VALUES "
                            f"({', '.join(['%s'] * len(FACT_COLS))})", [[r[c] for c in FACT_COLS] for r in fact])
            cur.executemany("INSERT INTO audit.publication VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                            [list(r.values()) for r in pub])
    return {"database": pg.database_name(env), "dim_rows": len(dim), "fact_rows": len(fact), "masked": env != "prod"}
