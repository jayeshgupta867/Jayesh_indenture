"""Settings from environment variables (all optional for local use).

INDENTURE_VAR        folder for the database, secrets and broker state   (default ./var)
INDENTURE_ORIGIN     public URL of the app                                  (default http://localhost:8000)
INDENTURE_DEV        1 = show magic links on screen when no email server    (default 1 on localhost)
BROKER               sim | alpaca | fund (read-only view of var/fund_state)     (default sim)
SIM_CASH             starting cash of the simulated account                 (default 1000000)
ALPACA_KEY_ID, ALPACA_SECRET_KEY, ALPACA_LIVE=1 (live is never the default)
SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM   to email magic links
GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET                       to enable "Continue with Google"
INDENTURE_PUBLIC_DEMO 1 = public demo: seeds itself on start and anyone can enter a shared sandbox
INDENTURE_RISK_FILE  where the gateway reads today's risk forecast         (default <var>/risk_today.json)
RENDER_EXTERNAL_URL  set by Render; used as the origin when INDENTURE_ORIGIN is not set
"""
from __future__ import annotations

import os
import secrets
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Settings:
    var: Path
    origin: str
    rp_id: str
    secret: str
    dev: bool
    broker: str
    sim_cash: float
    indenture_dir: Path
    data_dir: Path
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "indenture@localhost"
    google_client_id: str | None = None
    google_client_secret: str | None = None
    demo: bool = False
    risk_file: Path | None = None

    @property
    def db(self) -> Path:
        return self.var / "indenture.db"


def load() -> Settings:
    var = Path(os.environ.get("INDENTURE_VAR", ROOT / "var")).resolve()
    var.mkdir(parents=True, exist_ok=True)
    secret_file = var / "session_secret"
    if not secret_file.exists():
        secret_file.write_text(secrets.token_urlsafe(48))
        secret_file.chmod(0o600)
    origin = (os.environ.get("INDENTURE_ORIGIN") or os.environ.get("RENDER_EXTERNAL_URL")
              or "http://localhost:8000").rstrip("/")
    host = urllib.parse.urlparse(origin).hostname or "localhost"
    return Settings(
        var=var, origin=origin, rp_id=host, secret=secret_file.read_text().strip(),
        dev=os.environ.get("INDENTURE_DEV", "1" if host in ("localhost", "127.0.0.1") else "0") == "1",
        broker=os.environ.get("BROKER", "sim"), sim_cash=float(os.environ.get("SIM_CASH", 1_000_000)),
        indenture_dir=ROOT / "indentures", data_dir=ROOT / "data",
        smtp_host=os.environ.get("SMTP_HOST"), smtp_port=int(os.environ.get("SMTP_PORT", 587)),
        smtp_user=os.environ.get("SMTP_USER"), smtp_password=os.environ.get("SMTP_PASSWORD"),
        smtp_from=os.environ.get("SMTP_FROM", "indenture@localhost"),
        google_client_id=os.environ.get("GOOGLE_CLIENT_ID"), google_client_secret=os.environ.get("GOOGLE_CLIENT_SECRET"),
        demo=os.environ.get("INDENTURE_PUBLIC_DEMO") == "1",
        risk_file=Path(os.environ.get("INDENTURE_RISK_FILE") or var / "risk_today.json"))
