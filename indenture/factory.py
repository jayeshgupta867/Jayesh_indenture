"""Wire settings into a running gateway, owner store and web app."""
from __future__ import annotations

import gzip
import os

import pandas as pd

from .auth.owners import Owners
from .brokers.sim import SimBroker
from .config import Settings
from .gateway import Gateway
from .payments.simcard import SimCard
from .risk import RiskFeed

FALLBACK_PRICES = {"AAPL": 278.0, "MSFT": 492.0, "NVDA": 177.0, "JPM": 315.0, "SPY": 676.0}


def last_closes(settings: Settings) -> dict[str, float]:
    """The simulated broker prices at the last real close in data/ (or a small fallback table)."""
    f = settings.data_dir / "close.csv.gz"
    if not f.exists():
        return dict(FALLBACK_PRICES)
    df = pd.read_csv(f, index_col=0)
    row = df.ffill().iloc[-1].dropna()
    return {k: float(v) for k, v in row.items()}


def build_broker(settings: Settings):
    if settings.broker == "alpaca":
        from .brokers.alpaca import AlpacaBroker
        return AlpacaBroker(os.environ.get("ALPACA_KEY_ID", ""), os.environ.get("ALPACA_SECRET_KEY", ""),
                            live=os.environ.get("ALPACA_LIVE") == "1")
    if settings.broker == "fund":
        from .brokers.fundview import FundLedgerView
        return FundLedgerView(settings.var / "fund_state")
    return SimBroker.load(settings.var / "sim_broker.json", last_closes(settings), settings.sim_cash, cost_bps=1.0)


def build(settings: Settings) -> tuple[Gateway, Owners]:
    gw = Gateway(settings.db, broker=build_broker(settings), card=SimCard(), risk=RiskFeed(settings.var / "risk_today.json"),
                 base=settings.indenture_dir)
    gw.card.frozen = gw.frozen()
    return gw, Owners(gw.conn)


def create_app():
    """ASGI entry point: `uvicorn indenture.factory:create_app --factory`."""
    from .config import load
    from .web.app import create_app as web
    settings = load()
    gw, owners = build(settings)
    return web(gw, owners, settings)
