"""Seeded defects: realistic bugs that can be switched on in the system under test.

A test suite is only trusted if it fails when the product is wrong. ``EDV_DEFECT=<name>[,<name>]`` switches a defect on,
and ``edv defects`` runs the suite against each one and requires at least one test of the expected kind to fail.
The release check refuses to run while any defect is switched on.
"""

from __future__ import annotations

import os

CATALOG: dict[str, dict[str, str]] = {
    "sttm-phone-raw": {"layer": "silver", "summary": "Silver keeps the raw phone string instead of E.164",
                       "caught_by": "mapping"},
    "zip-leading-zero": {"layer": "silver", "summary": "Silver casts ZIP to a number, so 02134 becomes 2134",
                         "caught_by": "mapping"},
    "match-threshold-low": {"layer": "mdm", "summary": "Auto-merge threshold lowered from 0.92 to 0.80",
                            "caught_by": "mdm"},
    "survivorship-oldest-email": {"layer": "mdm", "summary": "E-mail survivorship keeps the oldest value",
                                  "caught_by": "mdm"},
    "unmerge-no-audit": {"layer": "stewardship", "summary": "Unmerge writes no audit-history event",
                         "caught_by": "stewardship"},
    "override-not-persisted": {"layer": "mdm", "summary": "Manual overrides are lost on the next run",
                               "caught_by": "regression"},
    "incremental-double-load": {"layer": "bronze", "summary": "An already-loaded batch can be loaded again",
                                "caught_by": "etl"},
    "restart-not-idempotent": {"layer": "silver", "summary": "Restarting a failed step keeps its partial rows",
                               "caught_by": "etl"},
    "gold-drops-orphans": {"layer": "gold", "summary": "Orders without a known customer are silently dropped",
                           "caught_by": "reconciliation"},
    "lineage-missing-step": {"layer": "audit", "summary": "Lineage omits the MDM step", "caught_by": "etl"},
    "measure-net-includes-cancelled": {"layer": "semantic", "summary": "Net Revenue measure has no status filter",
                                       "caught_by": "bi"},
    "nonprod-pii-unmasked": {"layer": "serving", "summary": "Non-production copy skips PII masking",
                             "caught_by": "security"},
    "rls-region-leak": {"layer": "serving", "summary": "Row-level security policy is not created",
                        "caught_by": "security"},
    "supervisor-skips-authority": {"layer": "governance",
                                   "summary": "Supervisor approves actions outside the actor's authority",
                                   "caught_by": "governance"},
}


def active(name: str) -> bool:
    if name not in CATALOG:
        raise KeyError(f"unknown defect {name!r}")
    return name in {d.strip() for d in os.environ.get("EDV_DEFECT", "").split(",") if d.strip()}


def any_active() -> list[str]:
    return [d.strip() for d in os.environ.get("EDV_DEFECT", "").split(",") if d.strip()]
