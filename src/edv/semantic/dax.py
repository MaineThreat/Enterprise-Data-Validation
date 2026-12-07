"""A small DAX evaluator for testing a semantic model's measures against the Gold layer.

It reads measures from a TMDL file and translates a documented subset of DAX into SQL over gold.fact_orders joined
to gold.dim_customer:

    SUM(t[c])  COUNTROWS(t)  DISTINCTCOUNT(t[c])  DIVIDE(a, b[, alt])  [Measure]
    CALCULATE(expr, t[c] = "v", t[c] <> "v", ...)

and query shapes ``EVALUATE SUMMARIZECOLUMNS(t[c], "Name", [Measure], ...)`` and ``EVALUATE ROW("Name", [M], ...)``.
Anything else raises ``Unsupported``: the evaluator never guesses. Against a real tenant, the same queries run through
the Power BI executeQueries API (``edv.semantic.powerbi``) and the results are compared the same way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from edv import defects

MODEL = Path(__file__).with_name("model.tmdl")
ALIASES = {"fact_orders": "f", "dim_customer": "d"}


class Unsupported(ValueError):
    pass


def load_measures(path: Path = MODEL) -> dict[str, str]:
    measures = {}
    for line in path.read_text().splitlines():
        m = re.match(r"\s*measure\s+'([^']+)'\s*=\s*(.+)$", line)
        if m:
            measures[m.group(1)] = m.group(2).strip()
    if defects.active("measure-net-includes-cancelled"):
        measures["Net Revenue"] = "SUM(fact_orders[amount])"
    return measures


# ---------------------------------------------------------------- tokenizer and parser
TOKEN = re.compile(r"""\s*(?:(?P<str>"[^"]*")|(?P<num>\d+(?:\.\d+)?)|(?P<mref>\[[^\]]+\])|
    (?P<col>[A-Za-z_][A-Za-z0-9_]*\[[^\]]+\])|(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<op><>|=|\(|\)|,))""", re.X)


def tokenize(s: str) -> list[tuple[str, str]]:
    pos, out = 0, []
    s = s.strip()
    while pos < len(s):
        m = TOKEN.match(s, pos)
        if not m or m.end() == pos:
            raise Unsupported(f"cannot parse DAX near {s[pos:pos + 20]!r}")
        kind = m.lastgroup
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


@dataclass
class Node:
    kind: str  # call | col | mref | str | num | filter
    value: object
    args: list | None = None


class Parser:
    def __init__(self, text: str):
        self.toks = tokenize(text)
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self, expect=None):
        tok = self.peek()
        if expect and tok[1] != expect:
            raise Unsupported(f"expected {expect!r}, found {tok[1]!r}")
        self.i += 1
        return tok

    def parse(self) -> Node:
        node = self.expr()
        if self.i != len(self.toks):
            raise Unsupported(f"unexpected {self.peek()[1]!r}")
        return node

    def expr(self) -> Node:
        kind, val = self.take()
        if kind == "name" and self.peek()[1] != "(":
            return Node("table", val)  # e.g. COUNTROWS(fact_orders)
        if kind == "name":
            self.take("(")
            args = []
            while self.peek()[1] != ")":
                args.append(self.arg())
                if self.peek()[1] == ",":
                    self.take(",")
            self.take(")")
            return Node("call", val.upper(), args)
        if kind == "col":
            return Node("col", val)
        if kind == "mref":
            return Node("mref", val[1:-1])
        if kind == "str":
            return Node("str", val[1:-1])
        if kind == "num":
            return Node("num", float(val))
        raise Unsupported(f"unexpected token {val!r}")

    def arg(self) -> Node:
        left = self.expr()
        if self.peek()[1] in ("=", "<>"):
            op = self.take()[1]
            right = self.expr()
            if left.kind != "col" or right.kind not in ("str", "num"):
                raise Unsupported("filters must compare a column with a literal")
            return Node("filter", (left.value, op, right.value))
        return left


# ---------------------------------------------------------------- translation
def _col(ref: str) -> str:
    table, col = ref.split("[", 1)
    if table not in ALIASES:
        raise Unsupported(f"unknown table {table}")
    return f"{ALIASES[table]}.{col.rstrip(']')}"


def _lit(v) -> str:
    return str(v) if isinstance(v, float) else "'" + str(v).replace("'", "''") + "'"


class Translator:
    def __init__(self, measures: dict[str, str]):
        self.measures = measures

    def sql(self, node: Node, filters: tuple[str, ...] = (), depth: int = 0) -> str:
        if depth > 20:
            raise Unsupported("measure recursion too deep")
        flt = f" FILTER (WHERE {' AND '.join(filters)})" if filters else ""
        if node.kind == "mref":
            if node.value not in self.measures:
                raise Unsupported(f"unknown measure [{node.value}]")
            return self.sql(Parser(self.measures[node.value]).parse(), filters, depth + 1)
        if node.kind == "num":
            return str(node.value)
        if node.kind != "call":
            raise Unsupported(f"{node.kind} is not a scalar expression")
        f, args = node.value, node.args
        if f == "SUM":
            return f"COALESCE(SUM({_col(args[0].value)}){flt}, 0)"
        if f == "COUNTROWS":
            return f"COUNT(*){flt}"
        if f == "DISTINCTCOUNT":
            return f"COUNT(DISTINCT {_col(args[0].value)}){flt}"
        if f == "DIVIDE":
            a, b = self.sql(args[0], filters, depth + 1), self.sql(args[1], filters, depth + 1)
            alt = self.sql(args[2], filters, depth + 1) if len(args) > 2 else "NULL"
            return f"(CASE WHEN ({b}) = 0 THEN {alt} ELSE CAST({a} AS DOUBLE) / ({b}) END)"
        if f == "CALCULATE":
            new = list(filters)
            for a in args[1:]:
                if a.kind != "filter":
                    raise Unsupported("CALCULATE filter arguments must be column comparisons")
                col, op, val = a.value
                new.append(f"{_col(col)} {op} {_lit(val)}")
            return self.sql(args[0], tuple(new), depth + 1)
        raise Unsupported(f"function {f} is not supported")


def evaluate(con, measure: str, group_by: str | None = None, measures: dict[str, str] | None = None) -> dict:
    """Evaluate one measure, overall ({"__total__": v}) or per value of ``group_by`` (e.g. 'dim_customer[region]')."""
    measures = measures or load_measures()
    expr = Translator(measures).sql(Node("mref", measure))
    base = "FROM gold.fact_orders f LEFT JOIN gold.dim_customer d ON d.customer_sk = f.customer_sk"
    if group_by:
        g = _col(group_by)
        result = con.execute(f"SELECT {g} AS grp, {expr} AS v {base} GROUP BY 1 ORDER BY 1").fetchall()
        return {str(k): (float(v) if v is not None else None) for k, v in result}
    v = con.execute(f"SELECT {expr} {base}").fetchall()[0][0]
    return {"__total__": float(v) if v is not None else None}


def run_query(con, dax_query: str) -> dict:
    """Evaluate a DAX query and return rows in the executeQueries response shape."""
    q = " ".join(dax_query.split())
    m = re.fullmatch(r"EVALUATE (SUMMARIZECOLUMNS|ROW)\((.*)\)", q, re.I)
    if not m:
        raise Unsupported("only EVALUATE SUMMARIZECOLUMNS(...) and EVALUATE ROW(...) are supported")
    parts = [p.strip() for p in _split_args(m.group(2))]
    group = parts.pop(0) if m.group(1).upper() == "SUMMARIZECOLUMNS" else None
    if len(parts) % 2:
        raise Unsupported("expected name/measure pairs")
    pairs = [(parts[i].strip('"'), parts[i + 1].strip("[]")) for i in range(0, len(parts), 2)]
    per = {name: evaluate(con, meas, group) for name, meas in pairs}
    keys = sorted(next(iter(per.values())).keys()) if per else []
    out_rows = []
    for k in keys:
        row = {group: k} if group else {}
        for name, _ in pairs:
            row[f"[{name}]"] = per[name].get(k)
        out_rows.append(row)
    return {"results": [{"tables": [{"rows": out_rows}]}]}


def _split_args(s: str) -> list[str]:
    depth, cur, out, in_str = 0, "", [], False
    for ch in s:
        if ch == '"':
            in_str = not in_str
        if not in_str and ch in "([":
            depth += 1
        if not in_str and ch in ")]":
            depth -= 1
        if ch == "," and depth == 0 and not in_str:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out
