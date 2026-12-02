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

DEMO_OWNER = "demo@indenture.example"
DEMO_NAME = "Wolf of Gran Vía"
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
    gw = Gateway(settings.db, broker=build_broker(settings), card=SimCard(),
                 risk=RiskFeed(settings.risk_file or settings.var / "risk_today.json"), base=settings.indenture_dir)
    gw.card.frozen = gw.frozen()
    return gw, Owners(gw.conn)


def setup(gw: Gateway, owners: Owners, settings: Settings, email: str, name: str = "",
          indenture_file=None) -> list[str]:
    """First run: seal the indenture (once), add the Owner, issue agent tokens. Returns the token lines."""
    if not gw.indenture_versions():
        f = indenture_file or (settings.indenture_dir / "001.toml")
        gw.seal(open(f).read(), by="init", base=settings.indenture_dir)
    owners.ensure(email, name)
    for aid, terms in gw.indenture.agents.items():
        if terms.kind == "spending" and not gw.methods.list(aid):
            # the built-in simulated card becomes the agent's first (default) payment method
            gw.add_payment_method(aid, by="init", kind="debit", brand="Visa", last4=getattr(gw.card, "last4", "4821"),
                                  nickname="Everyday card")
    return [f"INDENTURE_TOKEN_{aid.upper()}={gw.register_agent(aid, by='init')}" for aid in gw.indenture.agents]


def seed_demo(gw: Gateway, owners: Owners, settings: Settings) -> bool:
    """Public demo: on an empty database, set up the shared demo Owner and replay the demo scenario.
    Returns True if it seeded (False if the database already had an indenture)."""
    if gw.indenture_versions():
        owners.ensure(DEMO_OWNER, DEMO_NAME)
        return False
    setup(gw, owners, settings, DEMO_OWNER, DEMO_NAME)
    from examples.demo_scenario import run
    run(gw)
    return True


def create_app():
    """ASGI entry point: `uvicorn indenture.factory:create_app --factory`."""
    from .config import load
    from .web.app import create_app as web
    settings = load()
    gw, owners = build(settings)
    if settings.demo:
        seed_demo(gw, owners, settings)
    return web(gw, owners, settings)
