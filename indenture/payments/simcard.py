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

    def charge(self, p: PaymentRequest, via: str | None = None) -> dict:
        """`via` names the Owner's payment method used (e.g. "Visa debit •••• 4821"); every method
        is simulated here, and the kill switch freezes them all at once."""
        if self.frozen:
            raise CardDeclined("card is frozen")
        c = {"auth_id": f"auth-{next(self._ids)}", "payee": p.payee, "amount": round(p.amount, 2),
             "currency": p.currency, "card": via or f"•••• {self.last4}"}
        self.charges.append(c)
        return c

    def freeze(self) -> None:
        self.frozen = True

    def unfreeze(self) -> None:
        self.frozen = False
