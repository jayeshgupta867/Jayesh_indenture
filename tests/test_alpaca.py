"""The Alpaca adapter against a fake HTTP session (no network, no keys)."""
import pytest

from indenture.brokers.alpaca import AlpacaBroker, PAPER
from indenture.brokers.sim import BrokerError
from indenture.core.models import OrderRequest


class Resp:
    def __init__(self, code, body):
        self.status_code, self._b, self.text = code, body, str(body)

    def json(self):
        return self._b


class FakeSession:
    def __init__(self):
        self.headers, self.calls = {}, []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        if url.endswith("/v2/account"):
            return Resp(200, {"equity": "100500.5", "cash": "40000", "last_equity": "100000"})
        if url.endswith("/v2/positions"):
            return Resp(200, [{"symbol": "AAPL", "qty": "10", "current_price": "200", "side": "long"},
                              {"symbol": "XOM", "qty": "-5", "current_price": "110", "side": "short"}])
        if "/trades/latest" in url:
            return Resp(200, {"trade": {"p": 401.25}}) if "MSFT" in url else Resp(404, {"message": "not found"})
        return Resp(404, {})

    def post(self, url, json=None, **kw):
        self.calls.append(("POST", url, json))
        if json["symbol"] == "BAD":
            return Resp(422, {"message": "insufficient buying power"})
        return Resp(200, {"id": "abc", "client_order_id": json["client_order_id"], "symbol": json["symbol"],
                          "side": json["side"], "qty": json["qty"], "status": "accepted", "filled_avg_price": None})

    def delete(self, url, **kw):
        return Resp(207, [{"id": "1"}, {"id": "2"}])


def test_paper_is_the_default_and_keys_are_headers():
    s = FakeSession()
    b = AlpacaBroker("key", "secret", session=s)
    assert b.base == PAPER and s.headers["APCA-API-KEY-ID"] == "key"


def test_account_positions_prices():
    b = AlpacaBroker("k", "s", session=FakeSession())
    assert b.account() == {"nav": 100500.5, "cash": 40000.0, "day_start_nav": 100000.0}
    pos = b.positions()
    assert pos["AAPL"].qty == 10 and pos["XOM"].qty == -5
    assert b.price("MSFT") == 401.25 and b.price("NOPE") is None      # fail closed


def test_orders_and_refusals():
    s = FakeSession()
    b = AlpacaBroker("k", "s", session=s)
    r = b.submit(OrderRequest("MSFT", "buy", 3))
    assert r["status"] == "accepted" and s.calls[-1][2]["type"] == "market"
    b.submit(OrderRequest("MSFT", "buy", 3, limit_price=400))
    assert s.calls[-1][2]["type"] == "limit" and s.calls[-1][2]["limit_price"] == "400"
    with pytest.raises(BrokerError, match="insufficient"):
        b.submit(OrderRequest("BAD", "buy", 1))
    assert b.cancel_open_orders() == 2


def test_missing_keys_refused():
    with pytest.raises(BrokerError):
        AlpacaBroker("", "")
