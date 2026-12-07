"""Data-quality rule engine: correctness, completeness, consistency, uniqueness, integrity and business rules."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from edv.pipeline.warehouse import load_config


@dataclass
class RuleResult:
    rule_id: str
    table: str
    dimension: str
    severity: str
    description: str
    total_rows: int
    failing_rows: int
    max_fail_pct: float
    passed: bool
    sample: list

    def as_dict(self):
        return asdict(self)


def _where(rule: dict) -> str:
    c = rule.get("column")
    kind = rule["check"]
    if kind == "not_null":
        return f"{c} IS NULL"
    if kind == "regex":
        return f"{c} IS NOT NULL AND NOT regexp_full_match({c}, '{rule['pattern']}')"
    if kind == "allowed_values":
        vals = ", ".join(f"'{v}'" for v in rule["values"])
        return f"{c} IS NULL OR {c} NOT IN ({vals})"
    if kind == "unique":
        return f"{c} IN (SELECT {c} FROM {rule['table']} GROUP BY {c} HAVING count(*) > 1)"
    if kind == "foreign_key":
        return f"{c} NOT IN (SELECT {rule['ref_column']} FROM {rule['ref_table']})"
    if kind == "sql":
        return rule["where"]
    raise ValueError(f"unknown check {kind}")


def describe(rule: dict) -> str:
    if rule.get("description"):
        return rule["description"]
    c = rule.get("column")
    return {"not_null": f"{c} is populated", "regex": f"{c} matches {rule.get('pattern')}",
            "allowed_values": f"{c} in {rule.get('values')}", "unique": f"{c} is unique",
            "foreign_key": f"{c} exists in {rule.get('ref_table')}.{rule.get('ref_column')}"}.get(rule["check"], "")


def run_rules(con, rules: list[dict] | None = None) -> list[RuleResult]:
    rules = rules if rules is not None else load_config("dq_rules.yaml")["rules"]
    out = []
    for rule in rules:
        where = _where(rule)
        total = con.execute(f"SELECT count(*) FROM {rule['table']}").fetchall()[0][0]
        failing = con.execute(f"SELECT count(*) FROM {rule['table']} WHERE {where}").fetchall()[0][0]
        sample = [list(map(str, r)) for r in con.execute(f"SELECT * FROM {rule['table']} WHERE {where} LIMIT 3")
                  .fetchall()] if failing else []
        limit = float(rule.get("max_fail_pct", 0.0))
        pct = 100.0 * failing / total if total else 0.0
        out.append(RuleResult(rule["id"], rule["table"], rule["dimension"], rule["severity"], describe(rule), total,
                              failing, limit, pct <= limit if limit else failing == 0, sample))
    return out


def summary(results: list[RuleResult]) -> dict:
    by_dim: dict[str, dict] = {}
    for r in results:
        d = by_dim.setdefault(r.dimension, {"rules": 0, "passed": 0})
        d["rules"] += 1
        d["passed"] += int(r.passed)
    return {"rules": len(results), "passed": sum(r.passed for r in results),
            "critical_failed": [r.rule_id for r in results if not r.passed and r.severity == "critical"],
            "failed": [r.rule_id for r in results if not r.passed], "by_dimension": by_dim}
