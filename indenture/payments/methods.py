"""The Owner's payment methods: which cards or accounts each spending agent may use.

Indenture never asks for or keeps a full card number. A method is a reference (in production,
a card issuer's or PayPal's token) plus what a person needs to recognise it: the brand, the last
four digits or a masked PayPal address, and a nickname. In this project every method is simulated.

Each method can carry its own per-purchase limit on top of the indenture's covenants, and one
method per agent is the default the agent pays with when it does not name one.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

SCHEMA = """
CREATE TABLE IF NOT EXISTS payment_methods(id TEXT PRIMARY KEY, agent TEXT, kind TEXT, brand TEXT,
    last4 TEXT, account TEXT, nickname TEXT, currency TEXT, max_per_purchase REAL, is_default INTEGER,
    created TEXT, created_by TEXT, removed_at TEXT);
"""
KINDS = {"debit": "Debit card", "credit": "Credit card", "paypal": "PayPal"}
BRANDS = ("Visa", "Mastercard", "American Express")
MAX_PER_AGENT = 10


class MethodError(ValueError):
    pass


@dataclass
class Method:
    id: str
    agent: str
    kind: str
    brand: str
    last4: str
    account: str
    nickname: str
    currency: str
    max_per_purchase: float | None
    is_default: bool
    created: str
    created_by: str

    @property
    def label(self) -> str:
        if self.kind == "paypal":
            return f"PayPal {self.account}"
        return f"{self.brand} {self.kind} •••• {self.last4}"

    @property
    def title(self) -> str:
        return self.nickname or self.label

    def to_dict(self) -> dict:
        return self.__dict__ | {"label": self.label, "title": self.title}


def mask_email(email: str) -> str:
    user, _, domain = email.partition("@")
    return f"{user[:1]}•••@{domain}"


def validate(kind: str, brand: str = "", last4: str = "", email: str = "", nickname: str = "",
             max_per_purchase=None) -> dict:
    """Check what the Owner typed and return the fields to store. Refuses anything that looks
    like a full card number: only the last four digits are ever accepted."""
    if kind not in KINDS:
        raise MethodError("choose debit card, credit card or PayPal")
    out = {"kind": kind, "brand": "", "last4": "", "account": "", "nickname": nickname.strip()[:40]}
    if kind == "paypal":
        email = email.strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise MethodError("enter the email address of the PayPal account")
        out["brand"], out["account"] = "PayPal", mask_email(email)
    else:
        digits = re.sub(r"[\s-]", "", last4 or "")
        if len(digits) > 4:
            raise MethodError("only the last 4 digits, please: Indenture never asks for or stores a full card number")
        if not re.fullmatch(r"\d{4}", digits):
            raise MethodError("the last 4 digits of the card, e.g. 4821")
        if brand not in BRANDS:
            raise MethodError("choose the card brand")
        out["brand"], out["last4"] = brand, digits
    if max_per_purchase not in (None, ""):
        try:
            v = float(str(max_per_purchase).replace(",", ""))
        except ValueError:
            raise MethodError("the limit must be a number") from None
        if v <= 0:
            raise MethodError("the limit must be above zero")
        out["max_per_purchase"] = v
    else:
        out["max_per_purchase"] = None
    return out


class PaymentMethods:
    def __init__(self, conn, clock):
        self.conn, self.clock = conn, clock
        conn.executescript(SCHEMA)

    def _row(self, r) -> Method:
        return Method(id=r[0], agent=r[1], kind=r[2], brand=r[3], last4=r[4], account=r[5], nickname=r[6],
                      currency=r[7], max_per_purchase=r[8], is_default=bool(r[9]), created=r[10], created_by=r[11])

    def list(self, agent: str | None = None) -> list[Method]:
        q, args = "SELECT * FROM payment_methods WHERE removed_at IS NULL", ()
        if agent:
            q, args = q + " AND agent=?", (agent,)
        return [self._row(r) for r in self.conn.execute(q + " ORDER BY is_default DESC, created", args)]

    def get(self, method_id: str, agent: str | None = None, include_removed=False) -> Method | None:
        r = self.conn.execute("SELECT * FROM payment_methods WHERE id=?", (method_id,)).fetchone()
        if not r or (r[12] and not include_removed) or (agent and r[1] != agent):
            return None
        return self._row(r)

    def default(self, agent: str) -> Method | None:
        return next((m for m in self.list(agent) if m.is_default), None)

    def add(self, agent: str, currency: str, by: str, make_default=False, **fields) -> Method:
        f = validate(**fields)
        existing = self.list(agent)
        if len(existing) >= MAX_PER_AGENT:
            raise MethodError(f"at most {MAX_PER_AGENT} payment methods per agent")
        mid = "pm_" + uuid.uuid4().hex[:10]
        default = make_default or not existing
        if default:
            self.conn.execute("UPDATE payment_methods SET is_default=0 WHERE agent=?", (agent,))
        self.conn.execute("INSERT INTO payment_methods VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                          (mid, agent, f["kind"], f["brand"], f["last4"], f["account"], f["nickname"], currency,
                           f["max_per_purchase"], int(default), _now(self.clock), by))
        return self.get(mid)

    def remove(self, method_id: str) -> Method:
        m = self.get(method_id)
        if not m:
            raise MethodError("no such payment method")
        self.conn.execute("UPDATE payment_methods SET removed_at=?, is_default=0 WHERE id=?",
                          (_now(self.clock), method_id))
        if m.is_default:
            nxt = next(iter(self.list(m.agent)), None)
            if nxt:
                self.conn.execute("UPDATE payment_methods SET is_default=1 WHERE id=?", (nxt.id,))
        return m

    def make_default(self, method_id: str) -> Method:
        m = self.get(method_id)
        if not m:
            raise MethodError("no such payment method")
        self.conn.execute("UPDATE payment_methods SET is_default=0 WHERE agent=?", (m.agent,))
        self.conn.execute("UPDATE payment_methods SET is_default=1 WHERE id=?", (method_id,))
        return self.get(method_id)


def _now(clock) -> str:
    return clock().strftime("%Y-%m-%dT%H:%M:%SZ")
