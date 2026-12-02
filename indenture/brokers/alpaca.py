"""Alpaca broker adapter (paper by default). Indenture holds the keys; agents never see them.

Set ALPACA_KEY_ID and ALPACA_SECRET_KEY (from https://app.alpaca.markets, paper account) and
BROKER=alpaca. Live trading needs ALPACA_LIVE=1 explicitly: the default endpoint is paper.
"""
from __future__ import annotations

import uuid

import requests

from ..core.models import OrderRequest, Position
from .sim import BrokerError

PAPER = "https://paper-api.alpaca.markets"
LIVE = "https://api.alpaca.markets"
DATA = "https://data.alpaca.markets"


class AlpacaBroker:
    name = "alpaca"

    def __init__(self, key_id: str, secret: str, live: bool = False, session: requests.Session | None = None,
                 timeout: float = 10.0):
        if not key_id or not secret:
            raise BrokerError("Alpaca keys missing: set ALPACA_KEY_ID and ALPACA_SECRET_KEY")
        self.base = LIVE if live else PAPER
        self.s = session or requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret})
        self.timeout = timeout
        self.name = "alpaca-live" if live else "alpaca-paper"

    def _get(self, url, **kw):
        r = self.s.get(url, timeout=self.timeout, **kw)
        if r.status_code >= 400:
            raise BrokerError(f"Alpaca {r.status_code}: {r.text[:200]}")
        return r.json()

    def account(self) -> dict:
        a = self._get(f"{self.base}/v2/account")
        return {"nav": float(a["equity"]), "cash": float(a["cash"]),
                "day_start_nav": float(a.get("last_equity") or a["equity"])}

    def positions(self) -> dict[str, Position]:
        out = {}
        for p in self._get(f"{self.base}/v2/positions"):
            q = float(p["qty"]) * (-1 if p.get("side") == "short" and float(p["qty"]) > 0 else 1)
            out[p["symbol"]] = Position(p["symbol"], q, float(p["current_price"]))
        return out

    def price(self, symbol: str) -> float | None:
        try:
            t = self._get(f"{DATA}/v2/stocks/{symbol.upper()}/trades/latest")
            return float(t["trade"]["p"])
        except (BrokerError, KeyError, ValueError, requests.RequestException):
            return None     # fail closed: no trusted price means exposure-based covenants reject

    def submit(self, order: OrderRequest) -> dict:
        body = {"symbol": order.symbol.upper(), "qty": str(order.qty), "side": order.side.lower(),
                "type": "limit" if order.limit_price else "market", "time_in_force": "day",
                "client_order_id": "ind-" + uuid.uuid4().hex[:20]}
        if order.limit_price:
            body["limit_price"] = str(order.limit_price)
        try:
            r = self.s.post(f"{self.base}/v2/orders", json=body, timeout=self.timeout)
        except requests.RequestException as e:
            raise BrokerError(f"Alpaca unreachable: {e}") from e
        if r.status_code >= 400:
            raise BrokerError(f"Alpaca refused the order ({r.status_code}): {r.text[:200]}")
        o = r.json()
        return {"broker_order_id": o["id"], "client_order_id": o.get("client_order_id"), "symbol": o["symbol"],
                "side": o["side"], "qty": float(o["qty"]), "status": o["status"],
                "price": float(o["filled_avg_price"]) if o.get("filled_avg_price") else None}

    def cancel_open_orders(self) -> int:
        r = self.s.delete(f"{self.base}/v2/orders", timeout=self.timeout)
        if r.status_code >= 400:
            raise BrokerError(f"Alpaca cancel failed ({r.status_code})")
        return len(r.json() or [])
