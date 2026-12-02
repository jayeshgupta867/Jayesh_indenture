"""Python client for agents. Standard library + requests only.

    from indenture.client import Indenture
    ind = Indenture("http://localhost:8000", token=os.environ["INDENTURE_TOKEN"])
    r = ind.order("MSFT", "buy", 40, reason="momentum")
    if r["status"] != "executed":
        print(r["message"])
"""
from __future__ import annotations

import requests


class IndentureAPIError(RuntimeError):
    pass


class Indenture:
    def __init__(self, base_url: str, token: str, timeout: float = 15.0, session: requests.Session | None = None):
        self.base = base_url.rstrip("/")
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}"})
        self.timeout = timeout

    def _call(self, method: str, path: str, **kw) -> dict:
        r = self.s.request(method, self.base + path, timeout=self.timeout, **kw)
        try:
            body = r.json()
        except ValueError:
            body = {"error": r.text[:200]}
        if r.status_code >= 400:
            raise IndentureAPIError(body.get("error", f"HTTP {r.status_code}"))
        return body

    def order(self, symbol: str, side: str, qty: float, limit_price: float | None = None, reason: str = "") -> dict:
        return self._call("POST", "/v1/orders", json={"symbol": symbol, "side": side, "qty": qty,
                                                      "limit_price": limit_price, "reason": reason})

    def pay(self, payee: str, amount: float, currency: str, category: str = "", payee_account: str | None = None,
            reason: str = "", reference: str = "", message: str = "", method: str = "") -> dict:
        return self._call("POST", "/v1/payments", json={
            "payee": payee, "amount": amount, "currency": currency, "category": category,
            "payee_account": payee_account, "reason": reason, "reference": reference, "message": message,
            "method": method})

    def request(self, request_id: str) -> dict:
        return self._call("GET", f"/v1/requests/{request_id}")

    def messages(self) -> list[dict]:
        return self._call("GET", "/v1/messages")["messages"]

    def health(self) -> dict:
        return self._call("GET", "/v1/health")
