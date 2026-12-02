"""Append-only, hash-chained ledger of every request, decision and Owner action.

Each entry's hash covers its own content and the previous entry's hash, so editing or
deleting any past entry breaks every hash after it. verify() recomputes the chain.
"""
from __future__ import annotations

import hashlib
import sqlite3

from .covenants import canonical

GENESIS = "0" * 64


def init(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS ledger(
        seq INTEGER PRIMARY KEY, ts TEXT NOT NULL, kind TEXT NOT NULL, agent TEXT,
        body TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL)""")


def _hash(seq: int, ts: str, kind: str, agent: str | None, body: str, prev: str) -> str:
    return hashlib.sha256(f"{seq}|{ts}|{kind}|{agent or ''}|{body}|{prev}".encode()).hexdigest()


def append(conn: sqlite3.Connection, ts: str, kind: str, agent: str | None, body: dict) -> dict:
    row = conn.execute("SELECT seq, hash FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
    seq, prev = (row[0] + 1, row[1]) if row else (1, GENESIS)
    b = canonical(body)
    h = _hash(seq, ts, kind, agent, b, prev)
    conn.execute("INSERT INTO ledger VALUES (?,?,?,?,?,?,?)", (seq, ts, kind, agent, b, prev, h))
    return {"seq": seq, "ts": ts, "kind": kind, "agent": agent, "body": body, "hash": h}


def entries(conn: sqlite3.Connection, limit: int | None = None, desc: bool = True) -> list[dict]:
    import json
    q = "SELECT seq, ts, kind, agent, body, prev, hash FROM ledger ORDER BY seq " + ("DESC" if desc else "ASC")
    if limit:
        q += f" LIMIT {int(limit)}"
    return [{"seq": s, "ts": ts, "kind": k, "agent": a, "body": json.loads(b), "prev": p, "hash": h}
            for s, ts, k, a, b, p, h in conn.execute(q)]


def verify(conn: sqlite3.Connection) -> dict:
    prev, n = GENESIS, 0
    for seq, ts, kind, agent, body, p, h in conn.execute(
            "SELECT seq, ts, kind, agent, body, prev, hash FROM ledger ORDER BY seq"):
        n += 1
        if seq != n or p != prev or _hash(seq, ts, kind, agent, body, p) != h:
            return {"ok": False, "entries": n, "broken_at": seq}
        prev = h
    return {"ok": True, "entries": n, "head": prev}
