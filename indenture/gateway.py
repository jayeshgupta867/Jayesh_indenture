"""The gateway: the only path between an agent and money.

Agents hold an Indenture token that can only *request*. The gateway holds the broker and the
card, checks every request against the sealed indenture, executes what passes, queues what
needs the Owner, and records everything in the hash-chained ledger.

Owner powers (never available to an agent):
  approve / decline     a HELD request
  override              a one-time exception for one rejected or held request: only the named,
                        non-hard covenants are waived, everything else is re-checked, a trade is
                        executed by Indenture itself, and the exception can never be reused
  allow_retry           for a payment: a one-time permit the assistant may use to retry the same
                        purchase (same payee, amount within a margin, before a deadline)
  freeze / unfreeze     the kill switch, for one agent or all of them
  seal                  a new version of the indenture
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from .brokers.sim import BrokerError
from .core import covenants as cov
from .core import ledger
from .core.engine import evaluate
from .core.models import (Breach, Decision, OrderRequest, PaymentRequest, PortfolioState,
                          SpendState, Verdict)
from .payments.methods import MethodError, PaymentMethods
from .payments.simcard import CardDeclined

SCHEMA = """
CREATE TABLE IF NOT EXISTS indentures(version INTEGER PRIMARY KEY, number TEXT, text TEXT,
    digest TEXT, sealed_at TEXT, sealed_by TEXT);
CREATE TABLE IF NOT EXISTS agents(id TEXT PRIMARY KEY, token_hash TEXT UNIQUE, frozen INTEGER DEFAULT 0,
    created TEXT);
CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, agent TEXT, kind TEXT, body TEXT, verdict TEXT,
    status TEXT, decision TEXT, price REAL, result TEXT, created TEXT, expires TEXT,
    resolved_by TEXT, resolved_at TEXT);
CREATE TABLE IF NOT EXISTS permits(id TEXT PRIMARY KEY, agent TEXT, kind TEXT, request_id TEXT,
    match TEXT, waive TEXT, margin REAL, expires TEXT, used_at TEXT, created_by TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS payees(agent TEXT, key TEXT, name TEXT, account TEXT, trusted_at TEXT,
    PRIMARY KEY(agent, key));
CREATE TABLE IF NOT EXISTS spend(agent TEXT, month TEXT, amount REAL, PRIMARY KEY(agent, month));
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""

HOLD_TTL = {"order": timedelta(minutes=15), "payment": timedelta(hours=24)}
OVERRIDE_PRICE_BAND = 0.5      # % a price may move between rejection and override
OVERRIDE_TTL = timedelta(seconds=60)
RETRY_MARGIN = 0.05            # tax/shipping slack on a payment retry permit
RETRY_TTL = timedelta(minutes=30)


class GatewayError(RuntimeError):
    """An action that is not allowed (bad token, wrong state, hard covenant...)."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash_token(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


class Gateway:
    def __init__(self, db_path: str | Path = ":memory:", broker=None, card=None,
                 clock: Callable[[], datetime] = utcnow, risk: Callable[[], dict] | None = None,
                 base: Path | None = None):
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL") if str(db_path) != ":memory:" else None
        self.conn.executescript(SCHEMA)
        ledger.init(self.conn)
        self.broker, self.card, self.clock = broker, card, clock
        self.methods = PaymentMethods(self.conn, self.clock)
        self.risk = risk or (lambda: {"multiplier": 1.0, "note": ""})
        self.lock = threading.RLock()
        self.base = base            # folder that relative paths in the indenture (universe_file) refer to
        self._indenture: cov.Indenture | None = None
        row = self.conn.execute("SELECT text FROM indentures ORDER BY version DESC LIMIT 1").fetchone()
        if row:
            self._indenture = cov.parse(row[0], base=base)

    # ================================================================= setup
    @property
    def indenture(self) -> cov.Indenture:
        if self._indenture is None:
            raise GatewayError("no indenture has been sealed yet")
        return self._indenture

    def seal(self, text: str, by: str, base: Path | None = None) -> int:
        """Parse, validate and seal a new version. Invalid text is refused, never half-applied."""
        ind = cov.parse(text, base=base or self.base)
        with self.lock:
            v = (self.conn.execute("SELECT MAX(version) FROM indentures").fetchone()[0] or 0) + 1
            now = _iso(self.clock())
            self.conn.execute("INSERT INTO indentures VALUES (?,?,?,?,?,?)",
                              (v, ind.number, text, ind.digest, now, by))
            self._indenture = ind
            self._log("INDENTURE_SEALED", None, {"number": ind.number, "version": v,
                                                  "digest": ind.digest[:16], "by": by})
        return v

    def indenture_versions(self) -> list[dict]:
        return [dict(zip(("version", "number", "digest", "sealed_at", "sealed_by"), r)) for r in
                self.conn.execute("SELECT version, number, digest, sealed_at, sealed_by FROM indentures "
                                  "ORDER BY version DESC")]

    def register_agent(self, agent_id: str, by: str = "owner") -> str:
        """Issue a fresh token for an agent named in the indenture. Only its hash is stored."""
        self.indenture.terms(agent_id)
        tok = "ind_" + agent_id + "_" + secrets.token_urlsafe(24)
        with self.lock:
            self.conn.execute("INSERT INTO agents(id, token_hash, created) VALUES (?,?,?) "
                              "ON CONFLICT(id) DO UPDATE SET token_hash=excluded.token_hash",
                              (agent_id, _hash_token(tok), _iso(self.clock())))
            self._log("AGENT_TOKEN_ISSUED", agent_id, {"by": by, "scope": "request only"})
        return tok

    def authenticate(self, token: str) -> str:
        row = self.conn.execute("SELECT id FROM agents WHERE token_hash=?",
                                (_hash_token(token or ""),)).fetchone()
        if not row:
            raise GatewayError("invalid agent token")
        return row[0]

    # ================================================================= state
    def frozen(self, agent_id: str | None = None) -> bool:
        if self._kv("frozen_all") == "1":
            return True
        if agent_id:
            r = self.conn.execute("SELECT frozen FROM agents WHERE id=?", (agent_id,)).fetchone()
            return bool(r and r[0])
        return False

    def portfolio_state(self, agent_id: str, extra_prices: dict | None = None) -> PortfolioState:
        if self.broker is None:
            raise GatewayError("no broker connected")
        acct = self.broker.account()
        pos = self.broker.positions()
        terms = self.indenture.terms(agent_id)
        for s, p in pos.items():
            p.sector = terms.sectors.get(s)
        prices = {s: p.price for s, p in pos.items()}
        prices.update(extra_prices or {})
        nav = acct["nav"]
        peak = max(float(self._kv(f"peak_nav:{agent_id}") or 0), nav)
        self._set_kv(f"peak_nav:{agent_id}", str(peak))
        hour_ago = _iso(self.clock() - timedelta(hours=1))
        n = self.conn.execute("SELECT COUNT(*) FROM requests WHERE agent=? AND kind='order' AND created>=?",
                              (agent_id, hour_ago)).fetchone()[0]
        r = self.risk() or {}
        return PortfolioState(nav=nav, cash=acct["cash"], positions=pos, prices=prices,
                              day_start_nav=acct.get("day_start_nav"), peak_nav=peak, orders_last_hour=n,
                              risk_multiplier=float(r.get("multiplier", 1.0)), risk_note=r.get("note", ""))

    def spend_state(self, agent_id: str) -> SpendState:
        month = self.clock().strftime("%Y-%m")
        r = self.conn.execute("SELECT amount FROM spend WHERE agent=? AND month=?", (agent_id, month)).fetchone()
        payees = {k: a for k, a in self.conn.execute("SELECT key, account FROM payees WHERE agent=?", (agent_id,))}
        return SpendState(month_spent=r[0] if r else 0.0, payees=payees)

    def trust_payee(self, agent_id: str, name: str, account: str | None, by: str = "owner") -> None:
        key = PaymentRequest(name, 1, "EUR").payee_key
        self.conn.execute("INSERT INTO payees VALUES (?,?,?,?,?) ON CONFLICT(agent,key) DO UPDATE SET "
                          "account=excluded.account, trusted_at=excluded.trusted_at",
                          (agent_id, key, name, account, _iso(self.clock())))
        self._log("PAYEE_TRUSTED", agent_id, {"payee": name, "account": _mask(account), "by": by})

    # ================================================================= agent: orders
    def request_order(self, agent_id: str, order: OrderRequest) -> dict:
        with self.lock:
            if self.frozen(agent_id):
                dec = _kill_decision()
                return self._record(agent_id, "order", order, dec, "rejected", None)
            price = self.broker.price(order.symbol) if self.broker else None
            state = self.portfolio_state(agent_id, {order.symbol.upper(): price} if price else None)
            dec = evaluate(self.indenture.terms(agent_id), order, state)
            if self._used_override_exists(agent_id, "order", order.fingerprint()):
                dec.notes.append("an Owner override for this exact order was already used; overrides are single-use")
            if any(b.rule == "drawdown_freeze" for b in dec.breaches):
                self._freeze_agent(agent_id, "automatic: drawdown covenant breached")
            if dec.verdict == Verdict.APPROVED:
                return self._execute_order(agent_id, order, dec, price, None)
            status = "held" if dec.verdict == Verdict.HELD else "rejected"
            return self._record(agent_id, "order", order, dec, status, price)

    def _execute_order(self, agent_id, order, dec, price, rid, kind="ORDER_EXECUTED", by=None) -> dict:
        try:
            fill = self.broker.submit(order)
            if hasattr(self.broker, "persist"):
                self.broker.persist()
        except BrokerError as e:
            dec.notes.append(f"broker refused: {e}")
            return self._record(agent_id, "order", order, dec, "failed", price, rid=rid)
        return self._record(agent_id, "order", order, dec, "executed", price, result=fill, rid=rid,
                            log_kind=kind, by=by)

    # ================================================================= agent: payments
    def request_payment(self, agent_id: str, pay: PaymentRequest) -> dict:
        with self.lock:
            if self.frozen(agent_id):
                return self._record(agent_id, "payment", pay, _kill_decision(), "rejected", None)
            terms = self.indenture.terms(agent_id)
            permit = self._matching_permit(agent_id, pay)
            waive = set(json.loads(permit["waive"])) if permit else set()
            dec = self._evaluate_payment(agent_id, terms, pay, waive)
            if permit and dec.verdict == Verdict.APPROVED:
                dec.notes.append(f"retry permitted by the Owner (permit {permit['id'][:8]})")
                self.conn.execute("UPDATE permits SET used_at=? WHERE id=?", (_iso(self.clock()), permit["id"]))
                self._log("PERMIT_USED", agent_id, {"permit": permit["id"], "payee": pay.payee, "amount": pay.amount})
            elif permit is None and self._expired_or_used_permit(agent_id, pay):
                dec.notes.append("an Owner retry permit for this payee exists but is used, expired or too small")
            if dec.verdict == Verdict.APPROVED:
                return self._execute_payment(agent_id, pay, dec, None)
            status = "held" if dec.verdict == Verdict.HELD else "rejected"
            return self._record(agent_id, "payment", pay, dec, status, None)

    # ---------------------------------------------------------------- payment methods
    def _method_for(self, agent_id: str, pay: PaymentRequest):
        return self.methods.get(pay.method, agent=agent_id) if pay.method else self.methods.default(agent_id)

    def _method_breaches(self, agent_id: str, pay: PaymentRequest) -> list[Breach]:
        """The Owner's payment-method settings, checked next to the indenture. An agent with no
        methods set up pays with the built-in card (as before)."""
        if not self.methods.list(agent_id):
            return []
        m = self._method_for(agent_id, pay)
        if m is None:
            what = f"payment method {pay.method!r}" if pay.method else "a payment method (none is the default)"
            return [Breach("PM", "payment_method", f"{what} is not one the Owner allowed for this agent",
                           "reject", hard=True)]
        if m.max_per_purchase and pay.amount > m.max_per_purchase + 1e-9:
            return [Breach("PM", "method_limit", f"{pay.amount:,.2f} {pay.currency} is above the "
                           f"{m.max_per_purchase:,.0f} {m.currency} limit on {m.title}", "hold")]
        return []

    def _evaluate_payment(self, agent_id, terms, pay: PaymentRequest, waive: set) -> Decision:
        dec = evaluate(terms, pay, self.spend_state(agent_id), waive=waive)
        extra = self._method_breaches(agent_id, pay)
        if self.methods.list(agent_id) and not extra:
            dec.passed.append("PM")
        for b in extra:
            if b.section in waive and not b.hard:
                dec.waived.append(b.section)
            else:
                dec.breaches.append(b)
        if extra:
            dec.verdict = (Verdict.REJECTED if any(b.action == "reject" for b in dec.breaches) else
                           Verdict.HELD if dec.breaches else Verdict.APPROVED)
        return dec

    def add_payment_method(self, agent_id: str, by: str, make_default=False, **fields):
        with self.lock:
            terms = self.indenture.terms(agent_id)
            if terms.kind != "spending":
                raise GatewayError("payment methods are for spending agents")
            try:
                m = self.methods.add(agent_id, terms.currency, by, make_default=make_default, **fields)
            except MethodError as e:
                raise GatewayError(str(e)) from None
            self._log("PAYMENT_METHOD_ADDED", agent_id, {"method": m.id, "label": m.label, "nickname": m.nickname,
                                                         "limit": m.max_per_purchase, "default": m.is_default, "by": by})
            return m

    def remove_payment_method(self, method_id: str, by: str):
        with self.lock:
            try:
                m = self.methods.remove(method_id)
            except MethodError as e:
                raise GatewayError(str(e)) from None
            self._log("PAYMENT_METHOD_REMOVED", m.agent, {"method": m.id, "label": m.label, "by": by})
            return m

    def make_default_method(self, method_id: str, by: str):
        with self.lock:
            try:
                m = self.methods.make_default(method_id)
            except MethodError as e:
                raise GatewayError(str(e)) from None
            self._log("PAYMENT_METHOD_DEFAULT", m.agent, {"method": m.id, "label": m.label, "by": by})
            return m

    def _execute_payment(self, agent_id, pay, dec, rid, kind="PAYMENT_EXECUTED", by=None) -> dict:
        m = self._method_for(agent_id, pay)
        try:
            res = self.card.charge(pay, via=m.label if m else None)
            if m:
                res["method"] = m.id
        except CardDeclined as e:
            dec.notes.append(f"card refused: {e}")
            return self._record(agent_id, "payment", pay, dec, "failed", None, rid=rid)
        month = self.clock().strftime("%Y-%m")
        self.conn.execute("INSERT INTO spend VALUES (?,?,?) ON CONFLICT(agent,month) DO UPDATE SET "
                          "amount=amount+excluded.amount", (agent_id, month, pay.amount))
        if pay.payee_key not in self.spend_state(agent_id).payees:
            # a payee becomes known only once a payment to it passed every check or the Owner approved it
            self.conn.execute("INSERT OR IGNORE INTO payees VALUES (?,?,?,?,?)",
                              (agent_id, pay.payee_key, pay.payee, pay.payee_account, _iso(self.clock())))
        return self._record(agent_id, "payment", pay, dec, "executed", None, result=res, rid=rid,
                            log_kind=kind, by=by)

    # ================================================================= owner
    def pending(self) -> list[dict]:
        self._expire_holds()
        return self.list_requests(status="held")

    def approve(self, request_id: str, by: str) -> dict:
        """Approve a HELD request: only the covenants that held it are set aside; everything
        that would REJECT it is re-checked on fresh state first."""
        with self.lock:
            req = self._load(request_id, expect=("held",))
            held_sections = {b["section"] for b in req["decision"]["breaches"] if b["action"] == "hold"}
            return self._owner_execute(req, held_sections, by, "OWNER_APPROVED")

    def decline(self, request_id: str, by: str, note: str = "") -> dict:
        with self.lock:
            req = self._load(request_id, expect=("held",))
            self._resolve(request_id, "declined", by)
            self._log("OWNER_DECLINED", req["agent"], {"request": request_id, "by": by, "note": note,
                                                       "what": _what(req)})
            return self.get_request(request_id)

    def override(self, request_id: str, by: str, waive: list[str] | None = None) -> dict:
        """One-time exception for a REJECTED (or HELD) request. Hard covenants cannot be waived.
        Trades are executed by Indenture on the Owner's behalf; payments are charged directly."""
        with self.lock:
            req = self._load(request_id, expect=("rejected", "held"))
            breached = {b["section"]: b for b in req["decision"]["breaches"]}
            waive = set(waive or breached)
            hard = [s for s in waive if breached.get(s, {}).get("hard")]
            if hard:
                raise GatewayError(f"§{', §'.join(hard)} {'is' if len(hard) == 1 else 'are'} hard and cannot be overridden")
            if "K" in breached:
                raise GatewayError("the kill switch is on: unfreeze first")
            created = self.clock()
            if req["kind"] == "order" and req["price"]:
                now_px = self.broker.price(req["body"]["symbol"])
                drift = abs(now_px / req["price"] - 1) * 100 if now_px else float("inf")
                if drift > OVERRIDE_PRICE_BAND:
                    raise GatewayError(f"price moved {drift:.2f}% since the rejection (band "
                                       f"±{OVERRIDE_PRICE_BAND}%): look at it again with a fresh request")
            pid = self._permit(req, sorted(waive), 0.0, created + OVERRIDE_TTL, by, used=True)
            out = self._owner_execute(req, waive, by, "OWNER_OVERRIDE", permit=pid)
            return out

    def allow_retry(self, request_id: str, by: str, margin: float = RETRY_MARGIN,
                    ttl: timedelta = RETRY_TTL) -> dict:
        """For a payment the Owner now wants: a one-time permit the assistant may use to redo
        checkout. Bound to payee, currency and amount (+margin), single use, with a deadline."""
        with self.lock:
            req = self._load(request_id, expect=("rejected", "held", "declined", "expired"))
            if req["kind"] != "payment":
                raise GatewayError("retry permits are for payments; use override for orders")
            waive = [b["section"] for b in req["decision"]["breaches"] if not b["hard"]]
            pid = self._permit(req, waive, margin, self.clock() + ttl, by, used=False)
            if req["status"] == "held":
                self._resolve(request_id, "retry_permitted", by)
            body = req["body"]
            if body.get("payee_account"):
                self.trust_payee(req["agent"], body["payee"], body["payee_account"], by)
            self._log("RETRY_PERMIT_ISSUED", req["agent"], {
                "permit": pid, "request": request_id, "payee": body["payee"],
                "max_amount": round(body["amount"] * (1 + margin), 2), "currency": body["currency"],
                "expires": _iso(self.clock() + ttl), "by": by,
                "message_to_agent": "The Owner approved this exact purchase. You may retry it once before the deadline."})
            return {"permit": pid, "expires": _iso(self.clock() + ttl),
                    "max_amount": round(body["amount"] * (1 + margin), 2)}

    def freeze(self, by: str, agent_id: str | None = None) -> dict:
        with self.lock:
            if agent_id:
                self._freeze_agent(agent_id, f"kill switch by {by}")
            else:
                self._set_kv("frozen_all", "1")
                cancelled = self.broker.cancel_open_orders() if self.broker else 0
                if self.card:
                    self.card.freeze()
                for r in self.pending():
                    self._resolve(r["id"], "cancelled", by)
                self._log("KILL_SWITCH_ON", None, {"by": by, "open_orders_cancelled": cancelled,
                                                   "card_frozen": bool(self.card)})
            return {"frozen_all": self.frozen(), "agent": agent_id}

    def unfreeze(self, by: str, agent_id: str | None = None) -> dict:
        with self.lock:
            if agent_id:
                self.conn.execute("UPDATE agents SET frozen=0 WHERE id=?", (agent_id,))
                self._log("AGENT_UNFROZEN", agent_id, {"by": by})
            else:
                self._set_kv("frozen_all", "0")
                if self.card:
                    self.card.unfreeze()
                self._log("KILL_SWITCH_OFF", None, {"by": by})
            return {"frozen_all": self.frozen(), "agent": agent_id}

    # ================================================================= read
    def list_requests(self, status: str | None = None, agent: str | None = None, limit: int = 200) -> list[dict]:
        q, args = "SELECT * FROM requests WHERE 1=1", []
        if status:
            q += " AND status=?"; args.append(status)
        if agent:
            q += " AND agent=?"; args.append(agent)
        q += " ORDER BY created DESC, rowid DESC LIMIT ?"; args.append(limit)
        cur = self.conn.execute(q, args)
        cols = [c[0] for c in cur.description]
        return [self._row(dict(zip(cols, r))) for r in cur.fetchall()]

    def get_request(self, request_id: str) -> dict:
        cur = self.conn.execute("SELECT * FROM requests WHERE id=?", (request_id,))
        r = cur.fetchone()
        if not r:
            raise GatewayError(f"no request {request_id}")
        return self._row(dict(zip([c[0] for c in cur.description], r)))

    def ledger(self, limit: int | None = 100) -> list[dict]:
        return ledger.entries(self.conn, limit)

    def verify_ledger(self) -> dict:
        return ledger.verify(self.conn)

    def agents(self) -> list[dict]:
        out = []
        for aid, frozen, created in self.conn.execute("SELECT id, frozen, created FROM agents"):
            t = self.indenture.agents.get(aid)
            out.append({"id": aid, "name": t.name if t else aid, "kind": t.kind if t else "?",
                        "frozen": bool(frozen) or self.frozen(), "created": created})
        return out

    # ================================================================= internals
    def _owner_execute(self, req, waive, by, kind, permit=None) -> dict:
        aid = req["agent"]
        terms = self.indenture.terms(aid)
        if self.frozen(aid):
            raise GatewayError("trading is frozen: unfreeze first")
        if req["kind"] == "order":
            order = OrderRequest(**req["body"])
            price = self.broker.price(order.symbol)
            state = self.portfolio_state(aid, {order.symbol.upper(): price} if price else None)
            dec = evaluate(terms, order, state, waive=set(waive))
        else:
            pay = PaymentRequest(**req["body"])
            dec = self._evaluate_payment(aid, terms, pay, set(waive))
        if dec.verdict == Verdict.HELD:
            # Clauses that only ask for the Owner's approval are satisfied: the Owner is acting now.
            dec.waived += [b.section for b in dec.breaches]
            dec.breaches, dec.verdict = [], Verdict.APPROVED
        if dec.verdict != Verdict.APPROVED:
            others = "; ".join(f"§{b.section} {b.message}" for b in dec.breaches)
            raise GatewayError(f"still blocked by covenants you did not waive: {others}")
        dec.notes.append(f"{kind.replace('_', ' ').lower()} by {by}" + (f" (permit {permit[:8]})" if permit else ""))
        self._log(kind, aid, {"request": req["id"], "by": by, "waived": sorted(waive), "what": _what(req),
                              "single_use": True, "executed_by": "Indenture on the Owner's behalf"})
        if req["kind"] == "order":
            out = self._execute_order(aid, OrderRequest(**req["body"]), dec, req["price"], req["id"], by=by)
        else:
            pay = PaymentRequest(**req["body"])
            if pay.payee_account:
                self.trust_payee(aid, pay.payee, pay.payee_account, by)
            out = self._execute_payment(aid, pay, dec, req["id"], by=by)
        self.conn.execute("UPDATE requests SET resolved_by=?, resolved_at=? WHERE id=?",
                          (by, _iso(self.clock()), req["id"]))
        return out

    def _record(self, agent_id, kind, req, dec: Decision, status, price, result=None, rid=None,
                log_kind=None, by=None) -> dict:
        now = self.clock()
        body = asdict(req)
        if rid is None:
            rid = uuid.uuid4().hex[:12]
            expires = _iso(now + HOLD_TTL[kind]) if status == "held" else None
            self.conn.execute("INSERT INTO requests(id, agent, kind, body, verdict, status, decision, price, "
                              "result, created, expires) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                              (rid, agent_id, kind, cov.canonical(body), dec.verdict.value, status,
                               json.dumps(dec.to_dict()), price, json.dumps(result) if result else None,
                               _iso(now), expires))
        else:
            self.conn.execute("UPDATE requests SET status=?, decision=?, result=? WHERE id=?",
                              (status, json.dumps(dec.to_dict()), json.dumps(result) if result else None, rid))
        what = _what({"kind": kind, "body": body})
        entry = {"request": rid, "what": what, "verdict": dec.verdict.value, "status": status,
                 "breaches": [f"§{b.section} {b.message}" for b in dec.breaches]}
        if dec.waived:
            entry["waived"] = dec.waived
        if result:
            entry["result"] = result
        if by:
            entry["by"] = by
        self._log(log_kind or f"{kind.upper()}_{status.upper()}", agent_id, entry)
        return self.get_request(rid) | {"message": _agent_message(dec, status)}

    def _permit(self, req, waive, margin, expires, by, used) -> str:
        pid = uuid.uuid4().hex
        body = req["body"]
        match = ({"payee_key": PaymentRequest(**body).payee_key, "currency": body["currency"].upper(),
                  "max_amount": round(body["amount"] * (1 + margin), 2)} if req["kind"] == "payment"
                 else OrderRequest(**body).fingerprint())
        now = _iso(self.clock())
        self.conn.execute("INSERT INTO permits VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          (pid, req["agent"], req["kind"], req["id"], cov.canonical(match), json.dumps(waive),
                           margin, _iso(expires), now if used else None, by, now))
        return pid

    def _matching_permit(self, agent_id, pay: PaymentRequest) -> dict | None:
        now = _iso(self.clock())
        cur = self.conn.execute("SELECT * FROM permits WHERE agent=? AND kind='payment' AND used_at IS NULL "
                                "AND expires>=? ORDER BY created", (agent_id, now))
        cols = [c[0] for c in cur.description]
        for r in cur.fetchall():
            p = dict(zip(cols, r))
            m = json.loads(p["match"])
            if (m["payee_key"] == pay.payee_key and m["currency"] == pay.currency.upper()
                    and pay.amount <= m["max_amount"] + 1e-9):
                return p
        return None

    def _expired_or_used_permit(self, agent_id, pay) -> bool:
        for (m,) in self.conn.execute("SELECT match FROM permits WHERE agent=? AND kind='payment'", (agent_id,)):
            if json.loads(m).get("payee_key") == pay.payee_key:
                return True
        return False

    def _used_override_exists(self, agent_id, kind, fingerprint) -> bool:
        fp = cov.canonical(fingerprint)
        return self.conn.execute("SELECT 1 FROM permits WHERE agent=? AND kind=? AND match=? AND used_at IS NOT NULL",
                                 (agent_id, kind, fp)).fetchone() is not None

    def _load(self, request_id, expect) -> dict:
        self._expire_holds()
        req = self.get_request(request_id)
        if req["status"] not in expect:
            raise GatewayError(f"request {request_id} is {req['status']}, expected {' or '.join(expect)}")
        return req

    def _resolve(self, request_id, status, by):
        self.conn.execute("UPDATE requests SET status=?, resolved_by=?, resolved_at=? WHERE id=?",
                          (status, by, _iso(self.clock()), request_id))

    def _expire_holds(self):
        now = _iso(self.clock())
        for (rid, aid) in self.conn.execute("SELECT id, agent FROM requests WHERE status='held' AND expires<?",
                                            (now,)).fetchall():
            self._resolve(rid, "expired", "system")
            self._log("HOLD_EXPIRED", aid, {"request": rid})

    def _freeze_agent(self, agent_id, why):
        self.conn.execute("UPDATE agents SET frozen=1 WHERE id=?", (agent_id,))
        self._log("AGENT_FROZEN", agent_id, {"why": why})

    def _row(self, r: dict) -> dict:
        r["body"] = json.loads(r["body"])
        r["decision"] = json.loads(r["decision"])
        r["result"] = json.loads(r["result"]) if r.get("result") else None
        return r

    def _log(self, kind, agent, body) -> dict:
        return ledger.append(self.conn, _iso(self.clock()), kind, agent, body)

    def _kv(self, k):
        r = self.conn.execute("SELECT value FROM kv WHERE key=?", (k,)).fetchone()
        return r[0] if r else None

    def _set_kv(self, k, v):
        self.conn.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))


# --------------------------------------------------------------------------- helpers
def _kill_decision() -> Decision:
    return Decision(Verdict.REJECTED, [Breach("K", "kill_switch", "all trading and spending is frozen by the Owner",
                                              "reject", True)])


def _what(req: dict) -> str:
    b = req["body"]
    if req["kind"] == "order":
        return f"{b['side'].upper()} {b['qty']:g} {b['symbol'].upper()}"
    return f"{b['payee']} {b['amount']:,.2f} {b['currency']}"


def _agent_message(dec: Decision, status: str) -> str:
    """What the agent is told: the verdict and the clauses, so it can explain or adapt."""
    if status == "executed":
        return "approved and executed"
    if status == "held":
        return "held for the Owner: " + "; ".join(f"§{b.section} {b.message}" for b in dec.breaches)
    if status == "failed":
        return "approved but execution failed: " + "; ".join(dec.notes)
    return "rejected: " + "; ".join(f"§{b.section} {b.message}" for b in dec.breaches) + (
        (" · " + "; ".join(dec.notes)) if dec.notes else "")


def _mask(acct):
    if not acct:
        return None
    a = "".join(acct.split()).upper()
    return f"{a[:4]} •••• {a[-4:]}" if len(a) > 8 else a
