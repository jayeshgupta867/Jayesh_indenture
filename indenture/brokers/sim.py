"""A simulated broker so Indenture runs with no accounts.

Fills market orders immediately at the trusted price (limit orders only if the price is at
or better than the limit), with an optional cost in basis points. Prices come from the
operator (a dict or a callable), never from the agent.
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Callable

from ..core.models import OrderRequest, Position


class BrokerError(RuntimeError):
    pass


class SimBroker:
    name = "sim"

    def __init__(self, cash: float, prices: dict[str, float] | Callable[[str], float | None],
                 positions: dict[str, float] | None = None, cost_bps: float = 0.0):
        self.cash = float(cash)
        self._prices = prices
        self.qty: dict[str, float] = {k.upper(): float(v) for k, v in (positions or {}).items()}
        self.cost_bps = cost_bps
        self.fills: list[dict] = []
        self._ids = itertools.count(1)
        self.day_start_nav = self.nav()

    # -------------------------------------------------------------- market data
    def price(self, symbol: str) -> float | None:
        s = symbol.upper()
        p = self._prices(s) if callable(self._prices) else self._prices.get(s)
        return float(p) if p else None

    def set_prices(self, prices: dict[str, float]) -> None:
        if callable(self._prices):
            raise BrokerError("prices come from a callable")
        self._prices.update({k.upper(): v for k, v in prices.items()})

    # -------------------------------------------------------------- account
    def positions(self) -> dict[str, Position]:
        out = {}
        for s, q in self.qty.items():
            if abs(q) > 1e-9:
                out[s] = Position(s, q, self.price(s) or 0.0)
        return out

    def nav(self) -> float:
        return self.cash + sum(p.market_value for p in self.positions().values())

    def account(self) -> dict:
        return {"nav": self.nav(), "cash": self.cash, "day_start_nav": self.day_start_nav}

    def start_day(self) -> None:
        self.day_start_nav = self.nav()

    # -------------------------------------------------------------- orders
    def submit(self, order: OrderRequest) -> dict:
        px = self.price(order.symbol)
        if px is None:
            raise BrokerError(f"no price for {order.symbol}")
        side = order.side.lower()
        if order.limit_price and ((side == "buy" and px > order.limit_price) or
                                  (side == "sell" and px < order.limit_price)):
            raise BrokerError(f"limit {order.limit_price} not marketable at {px}")
        sign = 1 if side == "buy" else -1
        notional = sign * order.qty * px
        cost = abs(notional) * self.cost_bps / 10_000
        self.cash -= notional + cost
        s = order.symbol.upper()
        self.qty[s] = self.qty.get(s, 0.0) + sign * order.qty
        fill = {"broker_order_id": f"sim-{next(self._ids)}", "symbol": s, "side": side,
                "qty": order.qty, "price": px, "notional": round(abs(notional), 2), "cost": round(cost, 2)}
        self.fills.append(fill)
        return fill

    def cancel_open_orders(self) -> int:
        return 0   # simulated orders fill instantly, so nothing is ever open

    # -------------------------------------------------------------- persistence (for the web app)
    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps({"cash": self.cash, "qty": self.qty, "fills": self.fills,
                                          "day_start_nav": self.day_start_nav}, indent=1))

    @classmethod
    def load(cls, path: str | Path, prices, default_cash: float, cost_bps: float = 0.0) -> "SimBroker":
        p = Path(path)
        b = cls(default_cash, prices, cost_bps=cost_bps)
        if p.exists():
            st = json.loads(p.read_text())
            b.cash, b.qty, b.fills = st["cash"], st["qty"], st["fills"]
            b._ids = itertools.count(len(b.fills) + 1)
            b.day_start_nav = st.get("day_start_nav") or b.nav()
        b.path = p
        return b

    def persist(self) -> None:
        if getattr(self, "path", None):
            self.save(self.path)
