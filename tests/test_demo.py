"""Public demo mode: seeding on start, the Enter-demo button, and the shared account's limits."""
from __future__ import annotations

import asyncio
import re
import urllib.parse

from indenture.auth.owners import Owners
from indenture.config import load
from indenture.factory import DEMO_OWNER, build, seed_demo
from indenture.web.app import create_app


def _settings(tmp_path, monkeypatch, demo=True):
    monkeypatch.setenv("INDENTURE_VAR", str(tmp_path))
    monkeypatch.setenv("INDENTURE_ORIGIN", "http://localhost:8000")
    monkeypatch.setenv("INDENTURE_PUBLIC_DEMO", "1" if demo else "0")
    monkeypatch.delenv("INDENTURE_RISK_FILE", raising=False)
    return load()


class Client:
    """A tiny ASGI client with a cookie jar (no httpx needed)."""

    def __init__(self, app):
        self.app, self.cookies = app, {}

    def request(self, method, path, form=None):
        body = urllib.parse.urlencode(form or {}).encode()
        headers = [(b"host", b"localhost:8000")]
        if form is not None:
            headers.append((b"content-type", b"application/x-www-form-urlencoded"))
        if self.cookies:
            headers.append((b"cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()).encode()))
        scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
                 "headers": headers, "scheme": "http", "server": ("localhost", 8000), "client": ("127.0.0.1", 1),
                 "http_version": "1.1", "root_path": ""}
        out = {"status": None, "headers": [], "body": b""}
        sent = False

        async def receive():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(msg):
            if msg["type"] == "http.response.start":
                out["status"], out["headers"] = msg["status"], msg["headers"]
            elif msg["type"] == "http.response.body":
                out["body"] += msg.get("body", b"")

        asyncio.run(self.app(scope, receive, send))
        for k, v in out["headers"]:
            if k == b"set-cookie":
                name, val = v.decode().split(";", 1)[0].split("=", 1)
                self.cookies[name] = val
        out["text"] = out["body"].decode(errors="replace")
        out["location"] = dict(out["headers"]).get(b"location", b"").decode()
        return out

    def csrf(self, path="/signin"):
        page = self.request("GET", path)["text"]
        return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def test_seed_demo_fills_an_empty_database_once(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    gw, owners = build(s)
    assert seed_demo(gw, owners, s) is True
    assert owners.get(DEMO_OWNER)
    assert gw.pending(), "the demo leaves requests waiting for the Owner"
    n = len(gw.ledger(10_000))
    gw2, owners2 = build(s)
    assert seed_demo(gw2, owners2, s) is False, "a restart on the same database does not replay the scenario"
    assert len(gw2.ledger(10_000)) == n
    assert gw2.verify_ledger()["ok"]


def test_enter_demo_signs_in_as_the_shared_owner(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    gw, owners = build(s)
    seed_demo(gw, owners, s)
    c = Client(create_app(gw, owners, s))
    assert "Enter the live demo" in c.request("GET", "/signin")["text"]
    r = c.request("POST", "/signin/demo", {"csrf": c.csrf()})
    assert r["status"] == 303 and r["location"] == "/"
    home = c.request("GET", "/")
    assert home["status"] == 200 and "Public demo" in home["text"]
    assert "Wolf of Gran Vía" in home["text"]


def test_demo_button_needs_csrf_and_is_off_outside_demo_mode(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    gw, owners = build(s)
    seed_demo(gw, owners, s)
    c = Client(create_app(gw, owners, s))
    c.request("GET", "/signin")
    r = c.request("POST", "/signin/demo", {"csrf": "wrong"})
    assert r["location"] == "/signin"
    assert c.request("GET", "/")["location"] == "/signin", "no session without a valid form"

    s2 = _settings(tmp_path / "private", monkeypatch, demo=False)
    gw2, owners2 = build(s2)
    c2 = Client(create_app(gw2, owners2, s2))
    assert "Enter the live demo" not in c2.request("GET", "/signin")["text"]
    assert c2.request("POST", "/signin/demo", {"csrf": c2.csrf()})["status"] == 404


def test_shared_demo_account_cannot_add_a_passkey(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    gw, owners = build(s)
    seed_demo(gw, owners, s)
    app = create_app(gw, owners, s)
    c = Client(app)
    c.request("POST", "/signin/demo", {"csrf": c.csrf()})
    token = re.search(r'name="csrf" content="([^"]+)"', c.request("GET", "/security")["text"]).group(1)
    # JSON route: send the CSRF header the page's script would send
    scope_cookie = "; ".join(f"{k}={v}" for k, v in c.cookies.items()).encode()
    out = {}

    async def call():
        async def receive():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def send(msg):
            if msg["type"] == "http.response.start":
                out["status"] = msg["status"]
            elif msg["type"] == "http.response.body":
                out["body"] = out.get("body", b"") + msg.get("body", b"")
        await app({"type": "http", "method": "POST", "path": "/security/passkey/options", "raw_path": b"",
                   "query_string": b"", "scheme": "http", "server": ("localhost", 8000), "client": ("127.0.0.1", 1),
                   "http_version": "1.1", "root_path": "",
                   "headers": [(b"host", b"localhost:8000"), (b"cookie", scope_cookie),
                               (b"content-type", b"application/json"), (b"x-csrf", token.encode())]},
                  receive, send)
    asyncio.run(call())
    assert out["status"] == 400 and b"switched off" in out["body"]
    assert not Owners(gw.conn).passkeys(DEMO_OWNER)


def test_amend_changes_only_the_touched_lines():
    from pathlib import Path
    from indenture.core.covenants import amend, parse
    root = Path(__file__).resolve().parents[1] / "indentures"
    src = (root / "001.toml").read_text()
    out = amend(src, {"2.01": {"limit": 200}, "6.01": {"action": "reject"}, "2.03": {"categories": ["groceries"]}})
    ind = parse(out, base=root)
    assert ind.agents["assistant"].covenant("2.01").params["limit"] == 200
    assert ind.agents["assistant"].covenant("2.03").params["categories"] == ["groceries"]
    assert ind.agents["fund"].covenant("6.01").action == "reject"
    assert ind.agents["fund"].covenant("6.01").params["exempt"] == ["SPY"]
    import difflib
    diff = [l for l in difflib.unified_diff(src.split("\n"), out.split("\n"), lineterm="", n=0)
            if l[:1] in "+-" and l[:3] not in ("+++", "---")]
    assert len(diff) == 5, "two lines replaced, one added: comments and layout survive"


def test_amend_form_seals_a_new_version(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    gw, owners = build(s)
    seed_demo(gw, owners, s)
    c = Client(create_app(gw, owners, s))
    c.request("POST", "/signin/demo", {"csrf": c.csrf()})
    page = c.request("GET", "/indenture")["text"]
    token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    fields = dict(re.findall(r'name="(p:[^"]+)" value="([^"]*)"', page))
    fields |= {f"a:{sec}": act for sec, act in re.findall(r'name="a:([^"]+)" data-orig="([^"]+)"', page)}
    # nothing changed: nothing sealed
    c.request("POST", "/indenture/amend", {"csrf": token, **fields})
    assert len(gw.indenture_versions()) == 1
    # a bad number is refused
    c.request("POST", "/indenture/amend", {"csrf": token, **fields, "p:2.01:limit": "lots"})
    assert len(gw.indenture_versions()) == 1
    r = c.request("POST", "/indenture/amend", {"csrf": token, **fields, "p:2.01:limit": "200", "a:6.01": "reject"})
    assert r["status"] == 303 and len(gw.indenture_versions()) == 2
    assert gw.indenture.agents["assistant"].covenant("2.01").params["limit"] == 200
    assert gw.indenture.agents["fund"].covenant("6.01").action == "reject"
    assert gw.verify_ledger()["ok"]
