"""A simulated virtual card. Only Indenture holds it; agents never see the number.

charge() is the only way money leaves, and the gateway calls it only after the indenture
check. A frozen card refuses every charge, whoever calls it.
"""
from __future__ import annotations

import itertools

from ..core.models import PaymentRequest


class CardDeclined(RuntimeError):
    pass


class SimCard:
    name = "simcard"

    def __init__(self, last4: str = "4821", currency: str = "EUR"):
        self.last4 = last4
        self.currency = currency
        self.frozen = False
        self.charges: list[dict] = []
        self._ids = itertools.count(1)

    def charge(self, p: PaymentRequest) -> dict:
        if self.frozen:
            raise CardDeclined("card is frozen")
        c = {"auth_id": f"auth-{next(self._ids)}", "payee": p.payee, "amount": round(p.amount, 2),
             "currency": p.currency, "card": f"•••• {self.last4}"}
        self.charges.append(c)
        return c

    def freeze(self) -> None:
        self.frozen = True

    def unfreeze(self) -> None:
        self.frozen = False
