"""Silver: standardised, typed records following the source-to-target mapping (docs/sttm.md, config/sttm.yaml)."""

from __future__ import annotations

from datetime import datetime

from edv import defects
from edv.pipeline import standardize as s
from edv.pipeline.warehouse import bulk_insert, load_config

STATUSES = set(load_config("reference.yaml")["order_status"])


class SimulatedFailure(RuntimeError):
    """Raised by --fail-at to exercise recovery and restart."""


def _customer_rows(con, batch: int) -> list[list]:
    out = []
    for r in con.execute("SELECT * FROM bronze.crm WHERE _batch_id = ?", [batch]).fetchall():
        (crm_id, first, last, dob, email, phone, addr, city, state, postal, ssn, upd) = r[:12]
        out.append(["crm", crm_id, s.name(first), s.name(last), s.iso_date(dob, "%Y-%m-%d"), s.email(email),
                    s.phone(phone), s.street(addr), s.upper(city), s.upper(state), s.postal(postal), s.last4(ssn),
                    s.timestamp(upd), batch])
    for r in con.execute("SELECT * FROM bronze.erp WHERE _batch_id = ?", [batch]).fetchall():
        (no, full, bdate, email, tel, street, city, st, zip5, last4, mts) = r[:11]
        first, last = s.split_last_first(full)
        out.append(["erp", no, first, last, s.iso_date(bdate, "%m/%d/%Y"), s.email(email), s.phone(tel),
                    s.street(street), s.upper(city), s.upper(st), s.postal(zip5), s.last4(last4), s.timestamp(mts),
                    batch])
    for r in con.execute("SELECT * FROM bronze.ecom WHERE _batch_id = ?", [batch]).fetchall():
        (uid, given, family, email, mobile, addr, city, state, zipc, created) = r[:10]
        out.append(["ecom", uid, s.name(given), s.name(family), None, s.email(email), s.phone(mobile), s.street(addr),
                    s.upper(city), s.upper(state), s.postal(zipc), None, s.timestamp(created), batch])
    return out


def build(con, batch: int, run_id: str, fail_after_partial: bool = False) -> dict:
    if not defects.active("restart-not-idempotent"):
        con.execute("DELETE FROM silver.customer WHERE batch_id = ?", [batch])
        con.execute("DELETE FROM silver.orders WHERE batch_id = ?", [batch])
        con.execute("DELETE FROM silver.dq_exception WHERE batch_id = ?", [batch])
    orders, exceptions = [], []
    now = datetime.now()
    for r in con.execute("SELECT order_id, source, customer_key, order_date, amount, status FROM bronze.orders "
                         "WHERE _batch_id = ?", [batch]).fetchall():
        oid, src, ckey, odate, amount, status = r
        st = (status or "").strip().upper()
        try:
            amt = round(float(amount), 2)
        except (TypeError, ValueError):
            amt = None
        if st not in STATUSES:
            exceptions.append([run_id, batch, "order", oid, "DQ-ORD-STATUS", "status", status, now])
        if amt is None or amt <= 0:
            exceptions.append([run_id, batch, "order", oid, "DQ-ORD-AMOUNT", "amount", amount, now])
        orders.append([oid, (src or "").strip().lower(), (ckey or "").strip(), s.iso_date(odate, "%Y-%m-%d"), amt, st,
                       batch])
    bulk_insert(con, "silver.orders", orders)
    if exceptions:
        bulk_insert(con, "silver.dq_exception", exceptions)
        exceptions = []
    customers = _customer_rows(con, batch)
    # bronze keys are unique per file but a later batch can re-send a key: the newer record replaces the older one
    bulk_insert(con, "silver.customer_keys_tmp", [[c[0], c[1]] for c in customers])
    con.execute("DELETE FROM silver.customer USING silver.customer_keys_tmp k "
                "WHERE customer.source = k.c0 AND customer.source_key = k.c1")
    con.execute("DELETE FROM silver.customer_keys_tmp")
    half = len(customers) // 2 if fail_after_partial else len(customers)
    bulk_insert(con, "silver.customer", customers[:half])
    if fail_after_partial:
        raise SimulatedFailure(f"simulated failure in silver after {half} of {len(customers)} customer rows")

    for c in customers:
        if c[5] is None:
            exceptions.append([run_id, batch, "customer", f"{c[0]}:{c[1]}", "DQ-CUS-EMAIL", "email", None, now])
    if exceptions:
        bulk_insert(con, "silver.dq_exception", exceptions)
    return {"customers": len(customers), "orders": len(orders), "dq_exceptions": len(exceptions)}
