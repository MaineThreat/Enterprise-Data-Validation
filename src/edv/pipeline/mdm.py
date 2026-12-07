"""MDM: match, cluster, assign golden ids, survive attributes, keep history.

Every run recomputes candidate pairs from Silver, then applies what people decided earlier (steward match decisions,
approved unmerges, approved overrides), so those decisions survive reloads. The match agent proposes auto-merges;
the supervisor approves or escalates each one.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from datetime import datetime

from edv import defects
from edv.governance.supervisor import Supervisor
from edv.pipeline.warehouse import bulk_insert, canonical, load_config, rows

ATTRS = ["first_name", "last_name", "dob", "email", "phone", "address_line", "city", "state", "postal_code",
         "ssn_last4"]
ADDRESS = ["address_line", "city", "state", "postal_code"]


def thresholds() -> dict:
    t = dict(load_config("mdm.yaml")["match"]["thresholds"])
    if defects.active("match-threshold-low"):
        t["auto_merge"] = 0.80
    return t


# ------------------------------------------------------------------ candidate pairs and features
PAIR_SQL = """
WITH nick AS (SELECT * FROM (VALUES {nick_values}) t(nick, canon)),
r AS (
  SELECT c.source || ':' || c.source_key AS rid, c.*, COALESCE(n.canon, upper(c.first_name)) AS fn,
         upper(c.last_name) AS ln
  FROM silver.customer c LEFT JOIN nick n ON upper(c.first_name) = n.nick)
SELECT a.rid AS rec_a, b.rid AS rec_b,
  jaro_winkler_similarity(a.fn, b.fn) AS first_sim,
  jaro_winkler_similarity(a.ln, b.ln) AS last_sim,
  CASE WHEN a.dob IS NULL OR b.dob IS NULL THEN NULL ELSE a.dob = b.dob END AS dob_eq,
  CASE WHEN a.dob IS NULL OR b.dob IS NULL THEN FALSE
       ELSE year(a.dob) = year(b.dob) AND month(a.dob) = day(b.dob) AND day(a.dob) = month(b.dob) END AS dob_swap,
  CASE WHEN a.email IS NULL OR b.email IS NULL THEN NULL ELSE a.email = b.email END AS email_eq,
  CASE WHEN a.phone IS NULL OR b.phone IS NULL THEN NULL ELSE a.phone = b.phone END AS phone_eq,
  CASE WHEN a.postal_code IS NULL OR b.postal_code IS NULL THEN NULL ELSE a.postal_code = b.postal_code END
    AS postal_eq,
  CASE WHEN a.address_line IS NULL OR b.address_line IS NULL THEN NULL
       ELSE jaro_winkler_similarity(a.address_line, b.address_line) END AS addr_sim,
  CASE WHEN a.ssn_last4 IS NULL OR b.ssn_last4 IS NULL THEN NULL ELSE a.ssn_last4 = b.ssn_last4 END AS ssn_eq
FROM r a JOIN r b ON a.rid < b.rid AND (
  a.email = b.email OR a.phone = b.phone OR (a.ssn_last4 = b.ssn_last4 AND a.dob = b.dob)
  OR (left(a.ln, 3) = left(b.ln, 3) AND year(a.dob) = year(b.dob))
  OR (a.ln = b.ln AND a.postal_code = b.postal_code)
  OR (a.ssn_last4 = b.ssn_last4 AND a.ln = b.ln))
"""


def candidate_pairs(con) -> list[dict]:
    nick = load_config("reference.yaml")["nicknames"]
    values = ", ".join(f"('{k}', '{v}')" for k, v in nick.items())
    return rows(con, PAIR_SQL.format(nick_values=values))


def score(f: dict, cfg: dict) -> tuple[float, str, dict]:
    """Return (confidence, rule_id, flags) for one candidate pair."""
    fmap = {"first_name": f["first_sim"], "last_name": f["last_sim"], "dob": f["dob_eq"], "email": f["email_eq"],
            "phone": f["phone_eq"], "postal_code": f["postal_eq"], "ssn_last4": f["ssn_eq"],
            "address_line": f["addr_sim"]}
    best, rule_id = 0.0, "F1_WEIGHTED"
    for rule in cfg["rules"]:
        ok = True
        for attr, spec in rule["when"].items():
            v = fmap[attr]
            if spec == "equal":
                ok = ok and v is True
            else:
                ok = ok and v is not None and float(v) >= float(spec.lstrip(">="))
        if ok and rule["confidence"] > best:
            best, rule_id = rule["confidence"], rule["id"]
    num = den = 0.0
    for attr, w in cfg["weights"].items():
        v = fmap[attr]
        if v is None:
            continue
        agree = (1.0 if v else 0.0) if isinstance(v, bool) else max(0.0, (float(v) - 0.8) / 0.2)
        num += w * agree
        den += w
    fuzzy = round(num / den, 4) if den else 0.0
    if fuzzy > best:
        best, rule_id = fuzzy, "F1_WEIGHTED"
    flags = {"dob_conflict": f["dob_eq"] is False and not f["dob_swap"], "ssn_last4_conflict": f["ssn_eq"] is False}
    for flag, cap in (("dob_conflict", cfg["vetoes"]["dob_conflict"]),
                      ("ssn_last4_conflict", cfg["vetoes"]["ssn_last4_conflict"])):
        if flags[flag] and best > cap:
            best, rule_id = cap, f"{rule_id}+VETO_{flag.upper()}"
    return round(best, 4), rule_id, flags


def band(conf: float, t: dict) -> str:
    if conf >= t["auto_merge"]:
        return "AUTO"
    return "REVIEW" if conf >= t["review"] else "NO_MATCH"


# ------------------------------------------------------------------ clustering
class UnionFind:
    def __init__(self, items):
        self.p = {i: i for i in items}

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)

    def groups(self) -> dict[str, list[str]]:
        g = defaultdict(list)
        for i in self.p:
            g[self.find(i)].append(i)
        return {k: sorted(v) for k, v in g.items()}


# ------------------------------------------------------------------ survivorship
TRUST = {s: i for i, s in enumerate(load_config("mdm.yaml")["survivorship"]["source_trust"])}


def survive(members: list[dict], overrides: dict[str, tuple[str, str]]) -> tuple[dict, dict]:
    cfg = load_config("mdm.yaml")["survivorship"]

    def ts(m):
        return m["updated_at"] or datetime.min

    by_trust = sorted(members, key=lambda m: (TRUST[m["source"]], -ts(m).timestamp() if ts(m) != datetime.min else 0))
    by_recent = sorted(members, key=ts, reverse=not defects.active("survivorship-oldest-email"))
    by_recent_true = sorted(members, key=ts, reverse=True)
    out, prov = {}, {}

    def first_non_null(seq, attr):
        for m in seq:
            if m[attr] not in (None, ""):
                return m[attr], m["rid"]
        return None, None

    for attr in ("first_name", "last_name", "ssn_last4"):
        out[attr], prov[attr] = first_non_null(by_trust, attr)
    counts: dict = defaultdict(int)
    for m in members:
        if m["dob"]:
            counts[m["dob"]] += 1
    if counts:
        top = max(counts.values())
        cands = {d for d, n in counts.items() if n == top}
        out["dob"], prov["dob"] = first_non_null([m for m in by_trust if m["dob"] in cands], "dob")
    else:
        out["dob"], prov["dob"] = None, None
    out["email"], prov["email"] = first_non_null(by_recent, "email")
    out["phone"], prov["phone"] = first_non_null(by_recent_true, "phone")
    pref = [m for m in by_recent_true if m["source"] == cfg["address_source"] and m["address_line"]]
    rest = [m for m in by_recent_true if m["address_line"]]
    src = (pref or rest or [None])[0]
    for a in ADDRESS:
        out[a] = src[a] if src else None
        prov[a] = src["rid"] if src else None
    for attr, (value, request_id) in overrides.items():
        out[attr] = value
        prov[attr] = f"override:{request_id}"
    return out, prov


# ------------------------------------------------------------------ the run
def run(con, sup: Supervisor, run_id: str) -> dict:
    cfg = load_config("mdm.yaml")["match"]
    t = thresholds()
    now = datetime.now()
    recs = {r["rid"]: r for r in rows(con, "SELECT source || ':' || source_key AS rid, * FROM silver.customer")}
    pairs = candidate_pairs(con)
    decisions = {(d["rec_a"], d["rec_b"]): d for d in rows(
        con, "SELECT * FROM stewardship.match_decision QUALIFY row_number() OVER "
             "(PARTITION BY rec_a, rec_b ORDER BY ts DESC) = 1")}
    detached = {r[0] for r in con.execute("SELECT record_key FROM stewardship.unmerge").fetchall()}

    con.execute("DELETE FROM mdm.match_pair")
    scored = []
    for f in pairs:
        conf, rule_id, flags = score(f, cfg)
        b = band(conf, t)
        scored.append({**f, "confidence": conf, "rule_id": rule_id, "flags": flags, "band": b})
    bulk_insert(con, "mdm.match_pair",
                [[p["rec_a"], p["rec_b"], p["confidence"], p["rule_id"], p["band"],
                      canonical({k: p[k] for k in ("first_sim", "last_sim", "dob_eq", "email_eq", "phone_eq",
                                                   "postal_eq", "addr_sim", "ssn_eq")} | p["flags"]), run_id]
                     for p in scored])

    # tentative clusters from AUTO pairs give the supervisor the cluster size it needs to judge each merge
    auto = [p for p in scored if p["band"] == "AUTO" and (p["rec_a"], p["rec_b"]) not in decisions
            and p["rec_a"] not in detached and p["rec_b"] not in detached]
    tentative = UnionFind(recs)
    for p in auto:
        tentative.union(p["rec_a"], p["rec_b"])
    size = defaultdict(int)
    for rid in recs:
        size[tentative.find(rid)] += 1

    edges: list[tuple[str, str, str, float, str]] = []  # (a, b, rule, confidence, actor)
    agent_decisions, escalated = [], []
    for p in auto:
        d = sup.decide("match-agent", "AUTO_MERGE", f"{p['rec_a']}|{p['rec_b']}",
                       {"confidence": p["confidence"], "rule_id": p["rule_id"], **p["flags"],
                        "cluster_size": size[tentative.find(p["rec_a"])]})
        agent_decisions.append(d)
        if d.outcome == "APPROVED":
            edges.append((p["rec_a"], p["rec_b"], p["rule_id"], p["confidence"], "match-agent"))
        else:
            escalated.append(p)
    sup.record(agent_decisions, kind="DECISION_BATCH", actor="match-agent", run_id=run_id)
    for (a, b), d in decisions.items():
        if d["decision"] == "MERGE" and a not in detached and b not in detached:
            edges.append((a, b, "STEWARD", 1.0, d["decided_by"]))

    # stewardship queue: ambiguous pairs and escalated auto-merges that nobody has decided yet
    existing = {(r[0], r[1]) for r in con.execute("SELECT rec_a, rec_b FROM stewardship.task").fetchall()}
    new_tasks = []
    for p in [p for p in scored if p["band"] == "REVIEW"] + escalated:
        key = (p["rec_a"], p["rec_b"])
        if key in decisions or key in existing or p["rec_a"] in detached or p["rec_b"] in detached:
            continue
        existing.add(key)
        kind = "MATCH_REVIEW" if p["band"] == "REVIEW" else "ESCALATED_MERGE"
        new_tasks.append([f"T-{uuid.uuid4().hex[:10]}", kind, p["rec_a"], p["rec_b"], p["confidence"], p["rule_id"],
                          "OPEN", now, None, None, None, None])
    if new_tasks:
        bulk_insert(con, "stewardship.task", new_tasks)

    uf = UnionFind(recs)
    best_edge: dict[str, tuple[str, float, str]] = {}
    for a, b, rule, conf, actor in edges:
        uf.union(a, b)
        for r in (a, b):
            if r not in best_edge or conf > best_edge[r][1]:
                best_edge[r] = (rule, conf, actor)
    clusters = sorted(uf.groups().values(), key=lambda m: (-len(m), m[0]))

    stats = _assign_and_survive(con, sup, run_id, recs, clusters, best_edge, now)
    stats.update(pairs=len(scored), auto=len(auto), auto_approved=len(auto) - len(escalated),
                 escalated=len(escalated), review=sum(1 for p in scored if p["band"] == "REVIEW"),
                 new_tasks=len(new_tasks))
    return stats


def _assign_and_survive(con, sup, run_id, recs, clusters, best_edge, now) -> dict:
    prev = dict(con.execute("SELECT source || ':' || source_key, golden_id FROM mdm.xref WHERE active").fetchall())
    taken: set[str] = set()
    assignment: dict[str, str] = {}
    events = []
    for members in clusters:
        olds = sorted({prev[r] for r in members if r in prev} - taken)
        if olds:
            gid = olds[0]
            for retired in olds[1:]:
                events.append(["MERGE", "match-agent", gid, None, {"retired_golden_id": retired}])
        else:
            seq = con.execute("SELECT nextval('mdm.golden_seq')").fetchone()[0]
            gid = f"G{seq:06d}"
        taken.add(gid)
        for r in members:
            assignment[r] = gid

    changed = [r for r in recs if prev.get(r) != assignment[r]]
    new_xref = []
    for r in changed:
        rule, conf, actor = best_edge.get(r, ("SINGLETON", 1.0, "system"))
        src, key = r.split(":", 1)
        new_xref.append([src, key, assignment[r], rule, conf, actor, True, now, None, run_id])
        events.append(["ASSIGN", actor, assignment[r], r, {"from": prev.get(r), "rule": rule, "confidence": conf}])
    if changed:
        bulk_insert(con, "silver.customer_keys_tmp", [r.split(":", 1) for r in changed])
        con.execute("UPDATE mdm.xref SET active = FALSE, valid_to = ? FROM silver.customer_keys_tmp k "
                    "WHERE xref.source = k.c0 AND xref.source_key = k.c1 AND xref.active", [now])
        con.execute("DELETE FROM silver.customer_keys_tmp")
        bulk_insert(con, "mdm.xref", new_xref)

    overrides: dict[str, dict] = defaultdict(dict)
    if not defects.active("override-not-persisted"):
        for gid, attr, value, req in con.execute(
                "SELECT golden_id, attribute, value, request_id FROM stewardship.override WHERE active "
                "ORDER BY ts").fetchall():
            overrides[gid][attr] = (value, req)

    current = {r["golden_id"]: r for r in rows(con, "SELECT * FROM mdm.golden WHERE is_current")}
    by_golden: dict[str, list[dict]] = defaultdict(list)
    for r, gid in assignment.items():
        by_golden[gid].append(recs[r])
    versions, new_rows, closing = 0, [], []
    for gid, members in by_golden.items():
        attrs, prov = survive(members, overrides.get(gid, {}))
        h = hashlib.sha256(canonical([attrs, sorted(m["rid"] for m in members)]).encode()).hexdigest()
        cur = current.get(gid)
        if cur and cur["attr_hash"] == h:
            continue
        version = 1
        if cur:
            closing.append([gid, "CLOSED"])
            version = cur["version"] + 1
        new_rows.append([gid, version] + [attrs[a] for a in ATTRS]
                        + [len(members), canonical(prov), h, True, now, None, "ACTIVE", run_id])
        versions += 1
    retired = set(current) - set(by_golden)
    closing += [[gid, "RETIRED"] for gid in retired]
    if closing:
        bulk_insert(con, "silver.customer_keys_tmp", closing)
        con.execute("UPDATE mdm.golden SET is_current = FALSE, valid_to = ?, "
                    "status = CASE WHEN k.c1 = 'RETIRED' THEN 'RETIRED' ELSE status END "
                    "FROM silver.customer_keys_tmp k WHERE golden.golden_id = k.c0 AND golden.is_current", [now])
        con.execute("DELETE FROM silver.customer_keys_tmp")
    bulk_insert(con, "mdm.golden", new_rows)
    bulk_insert(con, "mdm.audit_history", [[f"H-{uuid.uuid4().hex[:12]}", now, actor, action, gid, rec,
                                            canonical(details), None] for action, actor, gid, rec, details in events])
    return {"records": len(recs), "golden_records": len(by_golden), "golden_versions_written": versions,
            "reassigned_records": len(changed), "retired_golden_ids": len(retired)}
