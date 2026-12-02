"""The Owner's account: sign-in by passkey, email magic link or Google, plus step-up checks.

Magic links are single-use, expire after 15 minutes and are stored only as hashes. Sensitive
actions (sealing an indenture, overriding a rejection, lifting the kill switch, issuing agent
tokens) require a passkey check in the last 5 minutes once the Owner has registered a passkey.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS owners(email TEXT PRIMARY KEY, name TEXT, user_id TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS passkeys(credential_id TEXT PRIMARY KEY, email TEXT, public_key_pem TEXT,
    sign_count INTEGER, label TEXT, created TEXT, last_used TEXT);
CREATE TABLE IF NOT EXISTS magic_links(token_hash TEXT PRIMARY KEY, email TEXT, expires TEXT, used INTEGER DEFAULT 0);
"""
LINK_TTL = timedelta(minutes=15)
STEP_UP_TTL = timedelta(minutes=5)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Owners:
    def __init__(self, conn: sqlite3.Connection, clock=_now):
        self.conn, self.clock = conn, clock
        conn.executescript(SCHEMA)

    # ---------------------------------------------------------------- accounts
    def ensure(self, email: str, name: str = "") -> dict:
        email = email.strip().lower()
        if not self.get(email):
            self.conn.execute("INSERT INTO owners VALUES (?,?,?,?)",
                              (email, name or email.split("@")[0].title(), secrets.token_hex(16), _iso(self.clock())))
        return self.get(email)

    def get(self, email: str) -> dict | None:
        r = self.conn.execute("SELECT email, name, user_id FROM owners WHERE email=?", (email.strip().lower(),)).fetchone()
        return dict(zip(("email", "name", "user_id"), r)) if r else None

    def any(self) -> bool:
        return self.conn.execute("SELECT 1 FROM owners LIMIT 1").fetchone() is not None

    # ---------------------------------------------------------------- magic links
    def magic_link(self, email: str) -> str | None:
        """A sign-in token, or None if the email is not an Owner (callers must not reveal which)."""
        if not self.get(email):
            return None
        tok = secrets.token_urlsafe(32)
        self.conn.execute("INSERT INTO magic_links(token_hash, email, expires) VALUES (?,?,?)",
                          (hashlib.sha256(tok.encode()).hexdigest(), email.strip().lower(),
                           _iso(self.clock() + LINK_TTL)))
        return tok

    def consume_link(self, tok: str) -> str | None:
        h = hashlib.sha256((tok or "").encode()).hexdigest()
        r = self.conn.execute("SELECT email, expires, used FROM magic_links WHERE token_hash=?", (h,)).fetchone()
        if not r or r[2] or r[1] < _iso(self.clock()):
            return None
        self.conn.execute("UPDATE magic_links SET used=1 WHERE token_hash=?", (h,))
        return r[0]

    # ---------------------------------------------------------------- passkeys
    def passkeys(self, email: str) -> list[dict]:
        cur = self.conn.execute("SELECT credential_id, label, created, last_used, sign_count FROM passkeys "
                                "WHERE email=? ORDER BY created", (email,))
        return [dict(zip(("credential_id", "label", "created", "last_used", "sign_count"), r)) for r in cur]

    def add_passkey(self, email: str, cred: dict, label: str) -> None:
        self.conn.execute("INSERT INTO passkeys VALUES (?,?,?,?,?,?,?)",
                          (cred["credential_id"], email, cred["public_key_pem"], cred["sign_count"],
                           label, _iso(self.clock()), None))

    def passkey(self, credential_id: str) -> dict | None:
        r = self.conn.execute("SELECT credential_id, email, public_key_pem, sign_count FROM passkeys "
                              "WHERE credential_id=?", (credential_id,)).fetchone()
        return dict(zip(("credential_id", "email", "public_key_pem", "sign_count"), r)) if r else None

    def touch_passkey(self, credential_id: str, count: int) -> None:
        self.conn.execute("UPDATE passkeys SET sign_count=?, last_used=? WHERE credential_id=?",
                          (count, _iso(self.clock()), credential_id))

    def all_credential_ids(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT credential_id FROM passkeys")]

    # ---------------------------------------------------------------- step-up
    def step_up_ok(self, email: str, verified_at: str | None) -> bool:
        if not self.passkeys(email):
            return True                      # no passkey yet: the signed-in session is the best we have
        return bool(verified_at) and verified_at >= _iso(self.clock() - STEP_UP_TTL)
