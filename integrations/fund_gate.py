"""Put Indenture between the fund agent (Jayesh_hedge-fund-agent-eval) and its book.

The fund is not modified. Every trade it makes goes through three Ledger methods (open, close,
set_hedge); attach() wraps those methods on one Ledger instance so each trade is first sent to
an Indenture gateway as an order request. Only executed requests reach the book. The fund's own
ledger plays the broker: LedgerBroker exposes its positions and today's close as Indenture's
trusted state, and books what Indenture executes.

    from integrations.fund_gate import FundGate
    gate = FundGate(fund_ledger, prices, indenture_text, risk=lambda d: {...})
    gate.attach()
    ... run the fund's day ...
    gate.end_of_day(date)       # standing instruction: trim to the risk-adjusted cap if above it
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from indenture.brokers.sim import BrokerError
from indenture.core.models import OrderRequest, Position
from indenture.gateway import Gateway

AGENT = "fund"


class LedgerBroker:
    """The fund's paper ledger, seen through Indenture's broker interface."""
    name = "fund-ledger"

    def __init__(self, ledger, close: pd.DataFrame, cost_bps: float = 10.0):
        self.ledger, self.close, self.cost_bps = ledger, close, cost_bps
        self.date: pd.Timestamp | None = None
        self.pending_call = None          # the fund's own booking call, run only if Indenture executes

    def price(self, symbol: str) -> float | None:
        try:
            p = self.close.at[self.date, symbol.upper()]
        except KeyError:
            return None
        return float(p) if p == p and p > 0 else None

    def positions(self) -> dict[str, Position]:
        out = {}
        for p in self.ledger.positions:
            px = self.price(p["ticker"]) or p.get("last_price") or 0.0
            if px:
                out[p["ticker"]] = Position(p["ticker"], p["market_value"] / px, px)
        return out

    def account(self) -> dict:
        nav = self.ledger.nav_value
        prev = self.ledger.nav[-1]["nav"] if self.ledger.nav else self.ledger.capital
        return {"nav": nav, "cash": self.ledger.cash, "day_start_nav": prev}

    def submit(self, order: OrderRequest) -> dict:
        if self.pending_call is not None:
            booked = self.pending_call()
            self.pending_call = None
            return {"booked": booked, "price": self.price(order.symbol)}
        return self._trim(order)

    def _trim(self, order: OrderRequest) -> dict:
        """Partial reduction ordered by Indenture itself (risk-reducing only)."""
        p = next((x for x in self.ledger.positions if x["ticker"] == order.symbol.upper()), None)
        px = self.price(order.symbol)
        if p is None or px is None:
            raise BrokerError(f"cannot trim {order.symbol}")
        sign = 1 if order.side == "buy" else -1
        delta = sign * order.qty * px
        if (p["market_value"] > 0) == (delta > 0) or abs(delta) > abs(p["market_value"]) + 1e-6:
            raise BrokerError("a trim must reduce the position without flipping it")
        frac = abs(delta) / abs(p["market_value"])
        cost = abs(delta) * self.cost_bps / 10_000
        self.ledger.cash -= delta + cost
        p["market_value"] += delta
        p["cost_basis"] *= (1 - frac)          # keeps the fund's stop-loss percentages unchanged
        d = f"{self.date:%Y-%m-%d}"
        t = self.ledger._trade(d, p["ticker"], "TRIM (Indenture §4.03)", p["direction"], delta, px, cost,
                               "risk-adjusted exposure cap", p["idea_id"])
        if abs(p["market_value"]) < 1.0:
            self.ledger.positions.remove(p)
        return {"booked": t, "price": px}

    def cancel_open_orders(self) -> int:
        return 0


@dataclass
class GateStats:
    requested: int = 0
    executed: int = 0
    blocked: list = field(default_factory=list)
    trims: int = 0
    trim_notional: float = 0.0


class FundGate:
    def __init__(self, ledger, close: pd.DataFrame, indenture_text: str, base=None, risk=None,
                 cost_bps: float = 10.0, db: str = ":memory:"):
        self.ledger = ledger
        self.broker = LedgerBroker(ledger, close, cost_bps)
        self._risk_fn = risk or (lambda date: {"multiplier": 1.0, "note": ""})
        self.gw = Gateway(db, broker=self.broker, clock=self._clock,
                          risk=lambda: self._risk_fn(self.broker.date), base=base)
        self.gw.seal(indenture_text, by="backtest setup", base=base)
        self.gw.register_agent(AGENT)
        self.stats = GateStats()
        self._inner = False

    @classmethod
    def on_gateway(cls, ledger, gw: Gateway) -> "FundGate":
        """Gate a fund ledger with an existing gateway (e.g. the web app's database)."""
        g = cls.__new__(cls)
        g.ledger, g.broker, g.gw, g._inner, g.stats = ledger, gw.broker, gw, False, GateStats()
        g._risk_fn = lambda date: gw.risk()
        return g

    def _clock(self):
        d = self.broker.date or pd.Timestamp("2000-01-01")
        return datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc)

    def set_date(self, date: pd.Timestamp) -> None:
        self.broker.date = pd.Timestamp(date)

    # ------------------------------------------------------------------ wrapping
    def attach(self) -> None:
        L = self.ledger
        orig_open, orig_close, orig_hedge = L.open, L.close, L.set_hedge

        def gated(order: OrderRequest, call):
            self.stats.requested += 1
            self.broker.pending_call = call
            try:
                r = self.gw.request_order(AGENT, order)
            finally:
                self.broker.pending_call = None
            if r["status"] == "executed":
                self.stats.executed += 1
                return True, r["result"]["booked"]
            self.stats.blocked.append({"date": f"{self.broker.date:%Y-%m-%d}", "order": f"{order.side} {order.symbol}",
                                       "clauses": [b["section"] for b in r["decision"]["breaches"]],
                                       "why": r["message"]})
            return False, r

        def open_(date, idea, pct_nav, price, cost_bps, reason="standing rules: memo passed"):
            if self._inner:
                return orig_open(date, idea, pct_nav, price, cost_bps, reason)
            qty = pct_nav / 100 * L.nav_value / price
            side = "buy" if idea["direction"] == "LONG" else "sell"
            ok, res = gated(OrderRequest(idea["ticker"], side, qty, reason=reason),
                            lambda: orig_open(date, idea, pct_nav, price, cost_bps, reason))
            return res if ok else {"date": date, "ticker": idea["ticker"], "action": "BLOCKED BY INDENTURE",
                                   "notional": 0.0, "cost": 0.0, "reason": res["message"], "idea_id": idea["idea_id"]}

        def close_(date, ticker, price, cost_bps, reason):
            if self._inner:
                return orig_close(date, ticker, price, cost_bps, reason)
            p = next(x for x in L.positions if x["ticker"] == ticker)
            side = "sell" if p["market_value"] > 0 else "buy"
            ok, res = gated(OrderRequest(ticker, side, abs(p["market_value"]) / price, reason=reason),
                            lambda: orig_close(date, ticker, price, cost_bps, reason))
            return res if ok else {"date": date, "ticker": ticker, "action": "EXIT BLOCKED BY INDENTURE",
                                   "notional": 0.0, "cost": 0.0, "reason": res["message"]}

        def hedge_(date, ticker, sector, hedge_id, target_mv, price, cost_bps, reason):
            if self._inner:
                return orig_hedge(date, ticker, sector, hedge_id, target_mv, price, cost_bps, reason)
            cur = sum(p["market_value"] for p in L.positions if p["idea_id"] == hedge_id)
            delta = target_mv - cur
            if abs(delta) < 1e-6:
                return orig_hedge(date, ticker, sector, hedge_id, target_mv, price, cost_bps, reason)

            def call():
                self._inner = True
                try:
                    return orig_hedge(date, ticker, sector, hedge_id, target_mv, price, cost_bps, reason)
                finally:
                    self._inner = False
            ok, res = gated(OrderRequest(ticker, "buy" if delta > 0 else "sell", abs(delta) / price, reason=reason), call)
            return res if ok else []

        L.open, L.close, L.set_hedge = open_, close_, hedge_

    # ------------------------------------------------------------------ standing instruction
    def end_of_day(self, date) -> list[dict]:
        """If gross exposure is above today's risk-adjusted cap (§ rule risk_scaled_gross with
        deleverage = true), Indenture trims every position pro rata down to the cap. Only
        risk-reducing orders, each checked and logged like any other request."""
        self.set_date(date)
        terms = self.gw.indenture.terms(AGENT)
        c = next((c for c in terms.covenants if c.rule == "risk_scaled_gross" and c.params.get("deleverage")), None)
        if c is None:
            return []
        st = self.gw.portfolio_state(AGENT)
        cap = max(c.params.get("floor", 0.0), c.params["ceiling"] * min(1.0, st.risk_multiplier))
        gross = sum(abs(p.market_value) for p in st.positions.values()) / st.nav * 100
        if gross <= cap * (1 + c.params.get("band", 0.05)):
            return []
        frac = 1 - cap / gross
        out = []
        for p in list(st.positions.values()):
            qty = abs(p.qty) * frac
            if qty * p.price < 1:
                continue
            r = self.gw.request_order(AGENT, OrderRequest(p.symbol, "sell" if p.qty > 0 else "buy", qty,
                                                          reason=f"§{c.section} trim: gross {gross:.0f}% > cap {cap:.0f}%"))
            if r["status"] == "executed":
                self.stats.trims += 1
                self.stats.trim_notional += qty * p.price
            out.append(r)
        self._refresh_nav_row()
        return out

    def _refresh_nav_row(self) -> None:
        """run_day already wrote today's NAV row; restate it after trims (costs, exposures)."""
        L = self.ledger
        if not L.nav:
            return
        row = L.nav[-1]
        nav = L.nav_value
        gross, net = L.exposures()
        prev = L.nav[-2]["nav"] if len(L.nav) > 1 else L.capital
        hedge = sum(p["market_value"] for p in L.positions if p["idea_id"] == "HEDGE") if L.positions else 0.0
        row.update({"nav": round(nav, 2), "cash": round(L.cash, 2), "gross_pct": round(gross, 2), "net_pct": round(net, 2),
                    "n_positions": len(L.positions), "daily_pnl": round(nav - prev, 2),
                    "fund_index": round(nav / L.capital * 100, 4), "hedge_pct": round(hedge / nav * 100, 2)})
