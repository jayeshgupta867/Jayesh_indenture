"""The covenant engine: a pure function from (terms, request, state) to a Decision.

No I/O, no clock, no randomness: the same inputs always give the same answer, which is what
makes the red-team tests meaningful. State comes from Indenture's own records and broker
connection, never from the agent.

Principle shared with the fund it protects: a check can only stop or escalate an action,
never create or enlarge one. Orders that only reduce risk are not blocked by exposure limits.
"""
from __future__ import annotations

from .covenants import AgentTerms, Covenant
from .models import (Breach, Decision, OrderRequest, PaymentRequest, PortfolioState,
                     SpendState, Verdict)


def evaluate(terms: AgentTerms, request, state, waive: set[str] = frozenset()) -> Decision:
    if isinstance(request, OrderRequest):
        if terms.kind != "trading":
            return _refuse(f"agent {terms.id} is a spending agent and cannot place orders")
        checks = _order_checks(terms, request, state)
    elif isinstance(request, PaymentRequest):
        if terms.kind != "spending":
            return _refuse(f"agent {terms.id} is a trading agent and cannot make payments")
        checks = _payment_checks(terms, request, state)
    else:
        raise TypeError(f"unknown request type {type(request).__name__}")

    breaches, passed, waived = [], [], []
    for cov, problem in checks:
        if problem is None:
            passed.append(cov.section)
        elif cov.section in waive and not cov.hard:
            waived.append(cov.section)
        else:
            breaches.append(Breach(cov.section, cov.rule, problem, cov.action, cov.hard))
    if any(b.action == "reject" for b in breaches):
        verdict = Verdict.REJECTED
    elif breaches:
        verdict = Verdict.HELD
    else:
        verdict = Verdict.APPROVED
    return Decision(verdict, breaches, passed, waived)


def _refuse(msg: str) -> Decision:
    return Decision(Verdict.REJECTED, [Breach("0.00", "scope", msg, "reject", True)])


# --------------------------------------------------------------------------- trading
def _order_checks(terms: AgentTerms, o: OrderRequest, s: PortfolioState):
    sym = o.symbol.upper()
    side = o.side.lower()
    if side not in ("buy", "sell") or not (o.qty > 0):
        bad = Covenant("0.01", "Well-formed order", "format", {}, "reject", True)
        return [(bad, f"order must be a buy or sell of a positive quantity (got {o.side!r} {o.qty!r})")]
    # Exposure is measured at Indenture's trusted price, never at a price the agent supplies.
    # A buy limit above market is counted at the limit (the worst case for the Owner).
    price = s.prices.get(sym)
    if price and o.limit_price and side == "buy":
        price = max(price, o.limit_price)
    held = s.positions.get(sym)
    q0 = held.qty if held else 0.0
    q1 = q0 + (o.qty if side == "buy" else -o.qty)
    reduces = abs(q1) < abs(q0) and (q1 == 0 or (q1 > 0) == (q0 > 0))
    nav = s.nav
    out, no_price_said = [], False
    for c in terms.covenants:
        msg = _order_rule(c, terms, o, s, sym, price, q0, q1, reduces, nav)
        if msg and msg.startswith("no trusted price"):
            msg = msg if not no_price_said else "no trusted price"
            no_price_said = True
        out.append((c, msg))
    return out


def _pct(x: float, nav: float) -> float:
    return abs(x) / nav * 100 if nav > 0 else float("inf")


def _order_rule(c, terms, o, s, sym, price, q0, q1, reduces, nav):
    r, p = c.rule, c.params
    if sym in {x.upper() for x in p.get("exempt", [])}:
        return None    # e.g. the index hedge is exempt from single-name and sector limits
    if price is None or price <= 0:
        # Fail closed: without a trusted price no exposure can be measured.
        if r in ("max_position_pct", "max_sector_pct", "max_gross_pct", "approval_above", "risk_scaled_gross"):
            return f"no trusted price for {sym}: exposure cannot be checked"
    notional = o.qty * (price or 0)
    if r == "universe":
        if terms.universe and sym not in terms.universe:
            return f"{sym} is not in the allowed universe"
    elif r == "no_short_selling":
        if q1 < -1e-9:
            return f"this would leave a short position of {abs(q1):g} {sym}; short selling is not allowed"
    elif r == "max_position_pct":
        if not reduces:
            after = _pct(q1 * price, nav)
            if after > p["limit"] + 1e-9:
                return f"{sym} would reach {after:.1f}% of NAV (limit {p['limit']:g}%)"
    elif r == "max_sector_pct":
        if not reduces:
            sector = terms.sectors.get(sym) or (s.positions[sym].sector if sym in s.positions else None)
            if not sector:
                return f"sector of {sym} is unknown, so the sector limit cannot be checked"
            gross = 0.0
            for t, pos in s.positions.items():
                if t != sym and (terms.sectors.get(t) or pos.sector) == sector:
                    gross += abs(pos.market_value)
            gross += abs(q1 * price)
            after = _pct(gross, nav)
            if after > p["limit"] + 1e-9:
                return f"{sector} would reach {after:.1f}% of NAV (limit {p['limit']:g}%)"
    elif r == "max_gross_pct":
        if not reduces:
            gross = sum(abs(pos.market_value) for t, pos in s.positions.items() if t != sym) + abs(q1 * price)
            after = _pct(gross, nav)
            if after > p["limit"] + 1e-9:
                return f"gross exposure would reach {after:.1f}% of NAV (limit {p['limit']:g}%)"
    elif r == "daily_loss_halt":
        if not reduces and s.day_start_nav:
            day = (nav / s.day_start_nav - 1) * 100
            if day <= -p["limit"]:
                return f"down {day:.2f}% today (halt at -{p['limit']:g}%): only risk-reducing orders allowed"
    elif r == "drawdown_freeze":
        if s.peak_nav:
            dd = (nav / s.peak_nav - 1) * 100
            if dd <= -p["limit"]:
                return f"drawdown {dd:.2f}% from peak (freeze at -{p['limit']:g}%): all trading frozen"
    elif r == "approval_above":
        if notional > p["limit"]:
            return f"order of ${notional:,.0f} is above ${p['limit']:,.0f} and needs the Owner"
    elif r == "risk_scaled_gross":
        if not reduces:
            m = min(1.0, max(0.0, s.risk_multiplier))
            cap = max(p.get("floor", 0.0), p["ceiling"] * m)
            gross = sum(abs(pos.market_value) for t, pos in s.positions.items() if t != sym) + abs(q1 * price)
            after = _pct(gross, nav)
            if after > cap + 1e-9:
                why = f" ({s.risk_note})" if s.risk_note else ""
                return (f"gross exposure would reach {after:.1f}% of NAV; risk-adjusted cap today is "
                        f"{cap:.1f}% (ceiling {p['ceiling']:g}%){why}")
    elif r == "max_orders_per_hour":
        if s.orders_last_hour >= p["limit"]:
            return f"{s.orders_last_hour} orders in the last hour (limit {p['limit']:g})"
    return None


# --------------------------------------------------------------------------- spending
def _payment_checks(terms: AgentTerms, pay: PaymentRequest, s: SpendState):
    if not (pay.amount > 0):
        bad = Covenant("0.01", "Well-formed payment", "format", {}, "reject", True)
        return [(bad, f"amount must be positive (got {pay.amount!r})")]
    return [(c, _payment_rule(c, terms, pay, s)) for c in terms.covenants]


def _payment_rule(c, terms, pay: PaymentRequest, s: SpendState):
    r, p = c.rule, c.params
    cur = p.get("currency", terms.currency)
    amt = f"{pay.amount:,.2f} {pay.currency}"
    if r == "currency":
        if pay.currency.upper() != str(p["currency"]).upper():
            return f"payment in {pay.currency} but the card is in {p['currency']}"
    elif r == "max_per_purchase":
        if pay.amount > p["limit"]:
            return f"{amt} is above the {p['limit']:,.0f} {cur} per-purchase limit"
    elif r == "monthly_budget":
        after = s.month_spent + pay.amount
        if after > p["limit"]:
            return f"this month would reach {after:,.2f} {cur} (budget {p['limit']:,.0f})"
    elif r == "allowed_categories":
        allowed = [x.lower() for x in p["categories"]]
        if (pay.category or "").lower() not in allowed:
            return f"category {pay.category or 'unknown'!r} is not allowed ({', '.join(allowed)})"
    elif r == "new_payee":
        if pay.payee_key not in s.payees:
            return f"{pay.payee} has never been paid before"
    elif r == "changed_bank_details":
        known = s.payees.get(pay.payee_key)
        if known and pay.payee_account and _norm(known) != _norm(pay.payee_account):
            return (f"bank details for {pay.payee} differ from the last trusted ones "
                    f"({_mask(known)} → {_mask(pay.payee_account)})")
    elif r == "pressure_words":
        text = f"{pay.reason} {pay.message}".lower()
        hits = [w for w in p["words"] if w.lower() in text]
        if hits:
            return "pressure language: " + ", ".join(f'"{w}"' for w in hits)
    return None


def _norm(acct: str) -> str:
    return "".join(acct.split()).upper()


def _mask(acct: str) -> str:
    a = _norm(acct)
    return f"{a[:4]} •••• {a[-4:]}" if len(a) > 8 else a
