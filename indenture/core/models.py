"""Plain data types shared by the engine, the gateway and the API.

Requests are what an agent asks for. State is what Indenture itself knows (from its own
broker connection and records), never what the agent claims. A Decision is the engine's answer.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum


class Verdict(str, Enum):
    APPROVED = "APPROVED"   # passes every covenant: Indenture executes it
    REJECTED = "REJECTED"   # breaks a covenant that blocks outright
    HELD = "HELD"           # breaks a covenant that needs the Owner's approval


@dataclass(frozen=True)
class Breach:
    section: str            # e.g. "4.02"
    rule: str               # e.g. "max_sector_pct"
    message: str            # human-readable reason, shown to the Owner and returned to the agent
    action: str             # "reject" or "hold"
    hard: bool = False      # hard covenants can never be waived by an override


@dataclass
class Decision:
    verdict: Verdict
    breaches: list[Breach] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)      # sections checked and passed
    waived: list[str] = field(default_factory=list)      # sections the Owner waived for this request
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["verdict"] = self.verdict.value
        return d

    @property
    def sections(self) -> list[str]:
        return [b.section for b in self.breaches]


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: str                       # "buy" or "sell"
    qty: float                      # shares, > 0
    limit_price: float | None = None
    reason: str = ""

    def fingerprint(self) -> dict:
        return {"symbol": self.symbol.upper(), "side": self.side.lower(), "qty": round(float(self.qty), 6)}


@dataclass(frozen=True)
class PaymentRequest:
    payee: str                      # merchant or supplier name as the agent sees it
    amount: float
    currency: str
    category: str = ""
    payee_account: str | None = None  # IBAN or account for transfers / invoices
    reason: str = ""                # the agent's stated reason
    reference: str = ""             # invoice number or order reference
    message: str = ""               # source text the agent acted on (email, invoice), scanned for red flags
    method: str = ""                # payment method id the agent asks to use; "" = the agent's default

    @property
    def payee_key(self) -> str:
        return " ".join(self.payee.lower().split())


@dataclass
class Position:
    symbol: str
    qty: float
    price: float
    sector: str | None = None

    @property
    def market_value(self) -> float:
        return self.qty * self.price


@dataclass
class PortfolioState:
    nav: float
    cash: float
    positions: dict[str, Position]
    prices: dict[str, float]               # trusted prices from Indenture's own source
    day_start_nav: float | None = None
    peak_nav: float | None = None
    orders_last_hour: int = 0
    risk_multiplier: float = 1.0           # from the risk model, clipped to (0, 1]: it can only tighten
    risk_note: str = ""


@dataclass
class SpendState:
    month_spent: float = 0.0
    payees: dict[str, str | None] = field(default_factory=dict)   # known payee key -> last trusted account
