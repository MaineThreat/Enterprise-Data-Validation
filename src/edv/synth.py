"""Deterministic synthetic enterprise sources with a hidden ground truth.

Three source systems describe the same people differently, the way real CRM, ERP and e-commerce systems do:

* CRM  (system of record): clean names, full synthetic SSN, ISO dates, may hold within-source duplicates.
* ERP  (billing): "LAST, FIRST" upper-case names, US dates, ZIP codes that lost their leading zero in an export,
  last four of the tax id, the billing address (sometimes newer than CRM's: the person moved).
* ECOM (web shop): nicknames, typos, other e-mail addresses, no date of birth.

Hard cases are planted on purpose: twins (same surname, address, phone and date of birth), parent and child with the
same name at the same address, people who moved, and common names shared by unrelated people.

Nothing here is real. SSNs use the 9xx area range, which the SSA never issues, and e-mail domains are reserved
example domains. The pipeline never reads ``truth/``; the tests do, as an independent oracle.
"""

from __future__ import annotations

import csv
import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from pathlib import Path

SEED = 20261207

NICKNAMES = {
    "Robert": "Bob", "William": "Bill", "Elizabeth": "Liz", "Katherine": "Kate", "James": "Jim", "Michael": "Mike",
    "Jennifer": "Jen", "Margaret": "Peggy", "Richard": "Rick", "Thomas": "Tom", "Christopher": "Chris",
    "Patricia": "Pat", "Daniel": "Dan", "Joseph": "Joe", "Susan": "Sue", "Anthony": "Tony", "Charles": "Charlie",
    "Deborah": "Debbie", "Samuel": "Sam", "Alexander": "Alex",
}
OTHER_FIRST = ["Maria", "Aisha", "Wei", "Priya", "Carlos", "Fatima", "Kwame", "Olga", "Hiro", "Grace", "Noah", "Liam",
               "Emma", "Olivia", "Ava", "Sofia", "Mateo", "Amara", "Diego", "Leila", "Yusuf", "Ingrid", "Tariq", "Mei"]
FIRST_NAMES = list(NICKNAMES) + OTHER_FIRST
LAST_NAMES = ["Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis", "Rodriguez", "Martinez",
              "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson", "Thomas", "Taylor", "Moore", "Jackson", "Martin",
              "Lee", "Perez", "Thompson", "White", "Harris", "Sanchez", "Clark", "Ramirez", "Lewis", "Robinson",
              "Walker", "Young", "Allen", "King", "Wright", "Scott", "Torres", "Nguyen", "Hill", "Flores", "Green",
              "Adams", "Nelson", "Baker", "Hall", "Rivera", "Campbell", "Mitchell", "Carter", "Roberts", "Okafor",
              "Kowalski", "Haddad", "Tanaka", "Lindqvist", "Mensah", "Petrov", "Abernathy", "Delacroix", "Oyelaran"]
STREETS = ["Main", "Oak", "Maple", "Cedar", "Pine", "Elm", "Washington", "Lake", "Hill", "Park", "Sunset", "Ridge",
           "Highland", "Church", "Mill", "River", "Spring", "Forest", "Meadow", "Harbor"]
STREET_TYPES = {"Street": "St", "Avenue": "Ave", "Road": "Rd", "Boulevard": "Blvd", "Lane": "Ln", "Drive": "Dr"}
# state -> (region, zip prefix, area code, cities)
STATES = {
    "MA": ("East", "021", "617", ["Boston", "Cambridge"]), "CT": ("East", "061", "860", ["Hartford", "Bristol"]),
    "NJ": ("East", "070", "973", ["Newark", "Montclair"]), "NY": ("East", "112", "718", ["Brooklyn", "Queens"]),
    "MD": ("East", "211", "410", ["Baltimore", "Towson"]), "PA": ("East", "191", "215", ["Philadelphia", "Media"]),
    "GA": ("South", "303", "404", ["Atlanta", "Decatur"]), "FL": ("South", "331", "305", ["Miami", "Hialeah"]),
    "TX": ("South", "752", "214", ["Dallas", "Irving"]), "NC": ("South", "276", "919", ["Raleigh", "Cary"]),
    "IL": ("Central", "606", "312", ["Chicago", "Evanston"]), "OH": ("Central", "441", "216", ["Cleveland", "Parma"]),
    "MN": ("Central", "554", "612", ["Minneapolis", "Edina"]), "MO": ("Central", "631", "314", ["St Louis", "Clayton"]),
    "CA": ("West", "941", "415", ["San Francisco", "Oakland"]), "WA": ("West", "981", "206", ["Seattle", "Renton"]),
    "OR": ("West", "972", "503", ["Portland", "Beaverton"]), "CO": ("West", "802", "303", ["Denver", "Aurora"]),
    "AZ": ("West", "850", "602", ["Phoenix", "Tempe"]),
}
EMAIL_DOMAINS = ["example.com", "example.org", "example.net"]


@dataclass
class Entity:
    entity_id: str
    first_name: str
    last_name: str
    dob: date
    email: str
    phone: str  # 10 digits
    street: str  # canonical long form, e.g. "12 Oak Street"
    city: str
    state: str
    zip5: str
    ssn: str
    kind: str = "regular"  # regular | twin | junior | mover | common_name
    moved_to: dict = field(default_factory=dict)  # newer address/phone/e-mail for movers

    @property
    def region(self) -> str:
        return STATES[self.state][0]


def _typo(rng: random.Random, s: str) -> str:
    if len(s) < 4:
        return s
    i = rng.randrange(1, len(s) - 2)
    return s[:i] + s[i + 1] + s[i] + s[i + 2:]


def _phone_fmt(rng: random.Random, digits: str) -> str:
    a, b, c = digits[:3], digits[3:6], digits[6:]
    return rng.choice([f"({a}) {b}-{c}", f"{a}.{b}.{c}", f"+1 {a} {b} {c}", f"{a}{b}{c}", f"1-{a}-{b}-{c}"])


def _street_variant(rng: random.Random, street: str) -> str:
    num, name, typ = street.split(" ", 2)
    abbr = STREET_TYPES[typ]
    return rng.choice([street, f"{num} {name} {abbr}", f"{num} {name.upper()} {abbr.upper()}", f"{num} {name} {abbr}."])


class Generator:
    def __init__(self, seed: int = SEED, n_entities: int = 1200):
        self.rng = random.Random(seed)  # nosec B311 - reproducible synthetic data, not security
        self.n = n_entities
        self.entities: list[Entity] = []
        self.records: dict[str, list[dict]] = {"crm": [], "erp": [], "ecom": []}
        self.record_entity: dict[str, str | None] = {}  # "crm:C000001" -> entity id
        self.orders: list[dict] = []
        self._ids = {"crm": 0, "erp": 0, "ecom": 0, "order": 0, "entity": 0}

    # ---------- entities ----------
    def _next(self, kind: str) -> int:
        self._ids[kind] += 1
        return self._ids[kind]

    def _new_entity(self, kind="regular", **over) -> Entity:
        r = self.rng
        state = over.pop("state", r.choice(list(STATES)))
        region, zp, area, cities = STATES[state]
        first = over.pop("first_name", r.choice(FIRST_NAMES))
        last = over.pop("last_name", r.choice(LAST_NAMES))
        n = self._next("entity")
        e = Entity(
            entity_id=f"E{n:05d}", first_name=first, last_name=last,
            dob=over.pop("dob", date(1940, 1, 1) + timedelta(days=r.randrange(0, 365 * 62))),
            email=over.pop("email", f"{first.lower()}.{last.lower()}{n}@{r.choice(EMAIL_DOMAINS)}"),
            phone=over.pop("phone", f"{area}{r.randrange(200, 999)}{r.randrange(1000, 9999)}"),
            street=over.pop("street", f"{r.randrange(1, 9999)} {r.choice(STREETS)} {r.choice(list(STREET_TYPES))}"),
            city=over.pop("city", r.choice(cities)), state=state,
            zip5=over.pop("zip5", f"{zp}{r.randrange(0, 99):02d}"),
            ssn=f"9{r.randrange(0, 99):02d}-{r.randrange(10, 99)}-{r.randrange(1000, 9999)}", kind=kind,
        )
        for k, v in over.items():
            setattr(e, k, v)
        self.entities.append(e)
        return e

    def build_entities(self):
        r = self.rng
        while len(self.entities) < self.n - 120:
            self._new_entity()
        # twins: same surname, address, landline and date of birth; different first names
        for _ in range(15):
            a = self._new_entity("twin")
            first_b = r.choice([f for f in OTHER_FIRST if f != a.first_name])
            self._new_entity("twin", first_name=first_b, last_name=a.last_name, dob=a.dob, phone=a.phone,
                             street=a.street, city=a.city, state=a.state, zip5=a.zip5)
        # parent and child with the same name at the same address (different dates of birth)
        for _ in range(10):
            a = self._new_entity("junior")
            self._new_entity("junior", first_name=a.first_name, last_name=a.last_name, phone=a.phone,
                             street=a.street, city=a.city, state=a.state, zip5=a.zip5,
                             dob=a.dob + timedelta(days=365 * 27 + r.randrange(0, 300)))
        # common names shared by unrelated people
        for _ in range(20):
            self._new_entity("common_name", first_name="James", last_name="Smith")
        # movers: ERP holds the newer address, phone and e-mail (same state, so the region is stable)
        for _ in range(30):
            e = self._new_entity("mover")
            _, zp, area, cities = STATES[e.state]
            e.moved_to = {
                "street": f"{r.randrange(1, 9999)} {r.choice(STREETS)} {r.choice(list(STREET_TYPES))}",
                "city": r.choice(cities), "zip5": f"{zp}{r.randrange(0, 99):02d}",
                "phone": f"{area}{r.randrange(200, 999)}{r.randrange(1000, 9999)}",
                "email": f"{e.first_name.lower()}{r.randrange(10, 99)}@{r.choice(EMAIL_DOMAINS)}",
            }

    # ---------- source records ----------
    def _crm(self, e: Entity, updated: date) -> dict:
        r = self.rng
        n = self._next("crm")
        rec = {
            "crm_id": f"C{n:06d}", "first_name": e.first_name + (" " if r.random() < 0.05 else ""),
            "last_name": e.last_name, "dob": "" if r.random() < 0.05 else e.dob.isoformat(),
            "email": e.email, "phone": _phone_fmt(r, e.phone), "address_line": _street_variant(r, e.street),
            "city": e.city, "state": e.state, "postal_code": e.zip5, "ssn": e.ssn, "updated_at": updated.isoformat(),
        }
        self.record_entity[f"crm:{rec['crm_id']}"] = e.entity_id
        return rec

    def _erp(self, e: Entity, updated: date) -> dict:
        r = self.rng
        n = self._next("erp")
        m = e.moved_to
        zip5 = m.get("zip5", e.zip5)
        rec = {
            "erp_cust_no": f"{100000 + n}", "full_name": f"{e.last_name.upper()}, {e.first_name.upper()}",
            "birth_date": e.dob.strftime("%m/%d/%Y"),
            "email_addr": (m.get("email", e.email)).upper() if r.random() < 0.4 else m.get("email", e.email),
            "tel": _phone_fmt(r, m.get("phone", e.phone)), "street": _street_variant(r, m.get("street", e.street)),
            "city": m.get("city", e.city).upper(), "st": e.state,
            # a spreadsheet round-trip upstream drops leading zeros from ZIP codes
            "zip5": zip5.lstrip("0") if zip5.startswith("0") and r.random() < 0.6 else zip5,
            "tax_id_last4": e.ssn[-4:], "modified_ts": f"{updated.isoformat()} 09:{r.randrange(10, 59)}:00",
        }
        self.record_entity[f"erp:{rec['erp_cust_no']}"] = e.entity_id
        return rec

    def _ecom(self, e: Entity, updated: date) -> dict:
        r = self.rng
        n = self._next("ecom")
        first = NICKNAMES.get(e.first_name, e.first_name) if r.random() < 0.35 else e.first_name
        if r.random() < 0.06:
            first = _typo(r, first)
        email = e.email if r.random() < 0.85 else f"{first.lower()}{r.randrange(100, 999)}@{r.choice(EMAIL_DOMAINS)}"
        rec = {
            "ecom_user_id": f"u{n:07d}", "given_name": first.lower() if r.random() < 0.5 else first,
            "family_name": e.last_name if r.random() > 0.04 else _typo(r, e.last_name), "email": email,
            "mobile": _phone_fmt(r, e.phone) if r.random() < 0.8 else "", "ship_addr": _street_variant(r, e.street),
            "ship_city": e.city, "ship_state": e.state, "ship_zip": e.zip5,
            "created": f"{updated.isoformat()}T12:00:00Z",
        }
        self.record_entity[f"ecom:{rec['ecom_user_id']}"] = e.entity_id
        return rec

    def build_records(self, entities: list[Entity], start: date, days: int):
        r = self.rng
        for e in entities:
            upd = start + timedelta(days=r.randrange(0, days))
            in_crm = r.random() < 0.85 or e.kind in ("twin", "junior", "mover")
            in_erp = r.random() < 0.70 or e.kind == "mover"
            in_ecom = r.random() < 0.60
            if not (in_crm or in_erp or in_ecom):
                in_crm = True
            if in_crm:
                self.records["crm"].append(self._crm(e, upd))
                if r.random() < 0.05:  # within-source duplicate typed in by a second agent
                    self.records["crm"].append(self._crm(e, upd + timedelta(days=3)))
            if in_erp:
                self.records["erp"].append(self._erp(e, upd + timedelta(days=r.randrange(1, 60))))
            if in_ecom:
                self.records["ecom"].append(self._ecom(e, upd + timedelta(days=r.randrange(1, 90))))

    # ---------- orders ----------
    def build_orders(self, entities: list[Entity], start: date, days: int, batch: int):
        r = self.rng
        by_entity: dict[str, list[tuple[str, str]]] = {}
        for key, ent in self.record_entity.items():
            src, sk = key.split(":", 1)
            if src in ("erp", "ecom"):
                by_entity.setdefault(ent, []).append((src, sk))
        for e in entities:
            keys = by_entity.get(e.entity_id)
            if not keys:
                continue
            for _ in range(int(r.expovariate(1 / 3.2))):
                src, sk = r.choice(keys)
                self.orders.append(self._order(src, sk, e.entity_id, start + timedelta(days=r.randrange(0, days)), batch))
        # orphans: orders whose customer key no longer exists in the source (deleted web accounts)
        for _ in range(max(3, len(self.orders) // 200)):
            self.orders.append(self._order("ecom", f"u9{r.randrange(100000, 999999)}", None,
                                           start + timedelta(days=r.randrange(0, days)), batch))

    def _order(self, src, sk, entity_id, d: date, batch: int) -> dict:
        r = self.rng
        n = self._next("order")
        status = r.choices(["COMPLETED", "CANCELLED", "RETURNED"], [85, 10, 5])[0]
        amount = round(min(2500.0, r.lognormvariate(4.3, 0.8)), 2)
        return {"order_id": f"O{n:07d}", "source": src, "customer_key": sk, "order_date": d.isoformat(),
                "amount": f"{amount:.2f}", "status": status if r.random() > 0.1 else status.lower(),
                "_entity": entity_id, "_batch": batch}


# ---------------------------------------------------------------- writers
SOURCE_COLUMNS = {
    "crm": ["crm_id", "first_name", "last_name", "dob", "email", "phone", "address_line", "city", "state", "postal_code",
            "ssn", "updated_at"],
    "erp": ["erp_cust_no", "full_name", "birth_date", "email_addr", "tel", "street", "city", "st", "zip5", "tax_id_last4",
            "modified_ts"],
    "ecom": ["ecom_user_id", "given_name", "family_name", "email", "mobile", "ship_addr", "ship_city", "ship_state",
             "ship_zip", "created"],
}
ORDER_COLUMNS = ["order_id", "source", "customer_key", "order_date", "amount", "status"]


def _write_csv(path: Path, cols: list[str], rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def generate(out: Path, seed: int = SEED, n_entities: int = 1200) -> dict:
    """Write landing files for batch 1 (history) and batch 2 (incremental) plus the hidden truth."""
    g = Generator(seed, n_entities)
    g.build_entities()
    batch1_entities = list(g.entities)
    g.build_records(batch1_entities, date(2024, 1, 1), 540)
    g.build_orders(batch1_entities, date(2025, 1, 1), 546, 1)
    snap = {k: len(v) for k, v in g.records.items()}
    n_orders_b1 = len(g.orders)
    for src, rows in g.records.items():
        _write_csv(out / "landing" / src / "batch_001.csv", SOURCE_COLUMNS[src], rows)
    _write_csv(out / "landing" / "orders" / "batch_001.csv", ORDER_COLUMNS, g.orders)

    # batch 2: new people, new records for existing people, e-mail changes, new orders and one late arrival
    r = g.rng
    new_entities = [g._new_entity() for _ in range(60)]
    existing = r.sample([e for e in batch1_entities if e.kind == "regular"], 40)
    g.build_records(new_entities, date(2026, 7, 1), 60)
    for e in existing:
        e.email = f"{e.first_name.lower()}.{e.last_name.lower()}.new@{r.choice(EMAIL_DOMAINS)}"
        g.records["crm"].append(g._crm(e, date(2026, 8, 15)))  # a newer CRM record with the changed e-mail
    g.build_orders(new_entities + existing, date(2026, 7, 1), 92, 2)
    late = dict(g.orders[n_orders_b1])  # a late-arriving order dated inside batch 1's window
    late.update(order_id=f"O{g._next('order'):07d}", order_date="2026-06-15", _batch=2)
    g.orders.append(late)
    for src, rows in g.records.items():
        _write_csv(out / "landing" / src / "batch_002.csv", SOURCE_COLUMNS[src], rows[snap[src]:])
    _write_csv(out / "landing" / "orders" / "batch_002.csv", ORDER_COLUMNS, g.orders[n_orders_b1:])

    truth = _truth(g)
    (out / "truth").mkdir(parents=True, exist_ok=True)
    for name, obj in truth.items():
        (out / "truth" / f"{name}.json").write_text(json.dumps(obj, indent=1, default=str, sort_keys=True))
    return {"records": {k: len(v) for k, v in g.records.items()}, "orders": len(g.orders),
            "entities": len(g.entities)}


def _truth(g: Generator) -> dict:
    ents = {e.entity_id: e for e in g.entities}
    entities = {}
    for e in g.entities:
        d = asdict(e)
        d["region"] = e.region
        entities[e.entity_id] = d
    totals: dict = {}
    for batch in (1, 2):
        orders = [o for o in g.orders if o["_batch"] <= batch]
        completed = [o for o in orders if o["status"].upper() == "COMPLETED"]
        by_region: dict[str, float] = {}
        for o in completed:
            reg = ents[o["_entity"]].region if o["_entity"] else "UNKNOWN"
            by_region[reg] = round(by_region.get(reg, 0.0) + float(o["amount"]), 2)
        totals[f"through_batch_{batch}"] = {
            "order_count": len(orders),
            "gross_revenue": round(sum(float(o["amount"]) for o in orders), 2),
            "net_revenue": round(sum(float(o["amount"]) for o in completed), 2),
            "net_revenue_by_region": dict(sorted(by_region.items())),
            "cancelled_orders": sum(1 for o in orders if o["status"].upper() == "CANCELLED"),
            "active_customers": len({o["_entity"] for o in completed if o["_entity"]}),
            "orphan_orders": sum(1 for o in orders if not o["_entity"]),
        }
    return {"entities": entities, "record_entity": g.record_entity, "totals": totals,
            "order_entity": {o["order_id"]: o["_entity"] for o in g.orders}}


def load_truth(root: Path) -> dict:
    return {p.stem: json.loads(p.read_text()) for p in (root / "truth").glob("*.json")}
