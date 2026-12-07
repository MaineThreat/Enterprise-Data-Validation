"""Simulated data stewards for the demo and the UAT tests.

The bot decides open match tasks with the generator's labelled answer key (the way a UAT tester works from a
prepared answer sheet), through the real stewardship API: every decision is role-checked by the supervisor and
covered by a signed receipt. It is never used by the pipeline itself.
"""

from __future__ import annotations

from edv.governance.supervisor import Supervisor
from edv.pipeline import stewardship


def resolve_open_tasks(con, sup: Supervisor, record_entity: dict[str, str], users=("ana.steward", "ben.steward")) -> dict:
    merged = kept_apart = 0
    for i, task in enumerate(stewardship.open_tasks(con)):
        same = record_entity.get(task["rec_a"]) == record_entity.get(task["rec_b"])
        stewardship.decide_match(con, sup, task["task_id"], users[i % len(users)], "MERGE" if same else "NO_MERGE")
        merged += same
        kept_apart += not same
    return {"merged": merged, "kept_apart": kept_apart}
