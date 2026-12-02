"""Read-only view of the fund's paper book (var/fund_state), for the dashboard (BROKER=fund).

The fund's orders are executed by `python -m integrations.run_fund`, which books them in this
ledger after Indenture approves them. The web app only reads it.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from ..core.models import OrderRequest, Position
from .sim import BrokerError


class FundLedgerView:
    name = "fund-ledger"

    def __init__(self, state: str | Path):
        self.state = Path(state)

    def _pos(self) -> pd.DataFrame:
        f = self.state / "positions.csv"
        return pd.read_csv(f) if f.exists() and f.stat().st_size else pd.DataFrame(columns=["ticker", "market_value", "last_price"])

    def positions(self) -> dict[str, Position]:
        out = {}
        for _, r in self._pos().iterrows():
            if r["last_price"]:
                out[r["ticker"]] = Position(r["ticker"], r["market_value"] / r["last_price"], float(r["last_price"]))
        return out

    def price(self, symbol: str) -> float | None:
        p = self.positions().get(symbol.upper())
        return p.price if p else None

    def account(self) -> dict:
        meta = self.state / "meta.json"
        if not meta.exists():
            return {"nav": 0.0, "cash": 0.0, "day_start_nav": None}
        m = json.loads(meta.read_text())
        nav = m["cash"] + sum(p.market_value for p in self.positions().values())
        navf = self.state / "nav.csv"
        prev = pd.read_csv(navf)["nav"].iloc[-2] if navf.exists() and len(pd.read_csv(navf)) > 1 else nav
        return {"nav": nav, "cash": m["cash"], "day_start_nav": prev}

    def submit(self, order: OrderRequest) -> dict:
        raise BrokerError("the fund's orders are executed by `python -m integrations.run_fund`, not from the web app")

    def cancel_open_orders(self) -> int:
        return 0
