import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from indenture.brokers.sim import SimBroker  # noqa: E402
from indenture.gateway import Gateway  # noqa: E402
from indenture.payments.simcard import SimCard  # noqa: E402

PRICES = {"AAPL": 200.0, "MSFT": 400.0, "NVDA": 150.0, "JPM": 250.0, "XOM": 110.0, "SPY": 600.0}


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def gw(clock):
    broker = SimBroker(cash=100_000, prices=dict(PRICES))
    g = Gateway(":memory:", broker=broker, card=SimCard(), clock=clock)
    g.seal((ROOT / "indentures" / "001.toml").read_text(), by="owner", base=ROOT / "indentures")
    g.tokens = {"fund": g.register_agent("fund"), "assistant": g.register_agent("assistant")}
    return g
