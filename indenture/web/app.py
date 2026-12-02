"""The Indenture web app and agent API (Starlette).

Owner pages are server-rendered HTML behind a signed session cookie with CSRF tokens.
Agents use a small JSON API with their bearer token; agent tokens cannot reach Owner routes.
"""
from __future__ import annotations

import json
import secrets
import smtplib
import urllib.parse
from dataclasses import asdict
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import requests as http
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from ..auth import webauthn as wa
from ..auth.owners import Owners
from ..core.covenants import amend as amend_text
from ..core.models import OrderRequest, PaymentRequest
from ..factory import DEMO_NAME, DEMO_OWNER
from ..gateway import Gateway, GatewayError, _what
from . import views

HERE = Path(__file__).parent
SENSITIVE = "sensitive"


def create_app(gw: Gateway, owners: Owners, settings) -> Starlette:
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.globals["describe"] = views.describe_covenant

    # ------------------------------------------------------------------ helpers
    def owner_of(request: Request):
        email = request.session.get("owner")
        return owners.get(email) if email else None

    def csrf(request: Request) -> str:
        if "csrf" not in request.session:
            request.session["csrf"] = secrets.token_urlsafe(24)
        return request.session["csrf"]

    def flash(request: Request, kind: str, text: str):
        request.session.setdefault("flashes", []).append([kind, text])

    def render(request: Request, name: str, **ctx):
        owner = owner_of(request)
        base = {"request": request, "owner": owner, "csrf": csrf(request),
                "flashes": request.session.pop("flashes", []), "broker_name": getattr(gw.broker, "name", "none"),
                "frozen_all": gw.frozen(), "origin": settings.origin, "demo": settings.demo,
                "demo_owner": bool(owner) and owner["email"] == DEMO_OWNER}
        if owner:
            base["pending_count"] = len(gw.pending())
            base["needs_stepup"] = bool(owners.passkeys(owner["email"])) and not owners.step_up_ok(
                owner["email"], request.session.get("stepup_at"))
        return templates.TemplateResponse(request, name, base | ctx)

    async def form_checked(request: Request):
        form = await request.form()
        if form.get("csrf") != request.session.get("csrf"):
            raise PermissionError("bad CSRF token")
        return form

    def json_checked(request: Request):
        if request.headers.get("x-csrf") != request.session.get("csrf"):
            raise PermissionError("bad CSRF token")

    def owner_route(fn=None, *, sensitive=False):
        def deco(f):
            async def wrapper(request: Request):
                owner = owner_of(request)
                if not owner:
                    return RedirectResponse("/signin", 303)
                if request.method == "POST":
                    try:
                        if request.headers.get("content-type", "").startswith("application/json"):
                            json_checked(request)
                        else:
                            request.state.form = await form_checked(request)
                    except PermissionError:
                        return PlainTextResponse("Forbidden: stale form, reload the page", 403)
                    if sensitive and not owners.step_up_ok(owner["email"], request.session.get("stepup_at")):
                        flash(request, "err", "Confirm with your passkey first (the button asks for it).")
                        return RedirectResponse(request.headers.get("referer") or "/", 303)
                request.state.owner = owner
                try:
                    return await f(request)
                except GatewayError as e:
                    flash(request, "err", str(e))
                    return RedirectResponse(request.headers.get("referer") or "/", 303)
            return wrapper
        return deco(fn) if fn else deco

    def sign_in(request: Request, email: str, method: str):
        request.session.clear()
        request.session["owner"] = email
        request.session["csrf"] = secrets.token_urlsafe(24)
        if method == "passkey":
            request.session["stepup_at"] = _iso_now()
        gw._log("OWNER_SIGNED_IN", None, {"by": email, "method": method})

    # ------------------------------------------------------------------ sign-in
    async def signin(request: Request):
        if owner_of(request):
            return RedirectResponse("/", 303)
        return render(request, "signin.html", has_passkeys=bool(owners.all_credential_ids()),
                      google=bool(settings.google_client_id), dev_link=request.session.pop("dev_link", None),
                      sent=request.query_params.get("sent"))

    async def signin_demo(request: Request):
        if not settings.demo:
            return PlainTextResponse("Not found", 404)
        try:
            await form_checked(request)
        except PermissionError:
            return RedirectResponse("/signin", 303)
        owners.ensure(DEMO_OWNER, DEMO_NAME)
        sign_in(request, DEMO_OWNER, "public demo")
        return RedirectResponse("/", 303)

    async def signin_email(request: Request):
        try:
            form = await form_checked(request)
        except PermissionError:
            return RedirectResponse("/signin", 303)
        email = (form.get("email") or "").strip().lower()
        tok = owners.magic_link(email)
        if tok:
            link = f"{settings.origin}/signin/link?token={tok}"
            if settings.smtp_host:
                _send_mail(settings, email, link)
            else:
                print(f"\n[indenture] Sign-in link for {email} (valid 15 minutes, single use):\n  {link}\n", flush=True)
                if settings.dev:
                    request.session["dev_link"] = link
        return RedirectResponse("/signin?sent=1", 303)

    async def signin_link(request: Request):
        email = owners.consume_link(request.query_params.get("token", ""))
        if not email:
            return render(request, "message.html", title="Link expired",
                          text="This sign-in link was already used or is older than 15 minutes.", back="/signin")
        sign_in(request, email, "magic link")
        return RedirectResponse("/", 303)

    async def passkey_options(request: Request):
        ch = wa.b64u(secrets.token_bytes(32))
        request.session["wa_challenge"] = ch
        return JSONResponse(wa.authentication_options(settings.rp_id, ch, owners.all_credential_ids()))

    async def passkey_verify(request: Request):
        body = await request.json()
        ch = request.session.pop("wa_challenge", None)
        pk = owners.passkey(body.get("id", ""))
        if not ch or not pk:
            return JSONResponse({"error": "unknown passkey or expired challenge"}, 400)
        try:
            n = wa.verify_authentication(body, ch, settings.origin, settings.rp_id, pk["public_key_pem"], pk["sign_count"])
        except (wa.WebAuthnError, KeyError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 400)
        owners.touch_passkey(pk["credential_id"], n)
        sign_in(request, pk["email"], "passkey")
        return JSONResponse({"ok": True, "next": "/"})

    async def google_start(request: Request):
        if not settings.google_client_id:
            return RedirectResponse("/signin", 303)
        state = secrets.token_urlsafe(24)
        request.session["g_state"] = state
        q = urllib.parse.urlencode({"client_id": settings.google_client_id, "response_type": "code",
                                    "scope": "openid email", "redirect_uri": f"{settings.origin}/auth/google/callback",
                                    "state": state, "prompt": "select_account"})
        return RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{q}", 303)

    async def google_callback(request: Request):
        if request.query_params.get("state") != request.session.pop("g_state", None):
            return PlainTextResponse("state mismatch", 400)
        try:
            tok = http.post("https://oauth2.googleapis.com/token", timeout=10, data={
                "code": request.query_params.get("code"), "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret, "grant_type": "authorization_code",
                "redirect_uri": f"{settings.origin}/auth/google/callback"}).json()
            info = http.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": tok["id_token"]},
                            timeout=10).json()
        except Exception as e:  # noqa: BLE001
            return render(request, "message.html", title="Google sign-in failed", text=str(e), back="/signin")
        email = (info.get("email") or "").lower()
        if info.get("aud") != settings.google_client_id or info.get("email_verified") not in ("true", True) \
                or not owners.get(email):
            return render(request, "message.html", title="Not the Owner",
                          text="That Google account is not the Owner of this Indenture.", back="/signin")
        sign_in(request, email, "google")
        return RedirectResponse("/", 303)

    async def signout(request: Request):
        request.session.clear()
        return RedirectResponse("/signin", 303)

    # ------------------------------------------------------------------ step-up & passkey registration
    @owner_route
    async def stepup_options(request: Request):
        ch = wa.b64u(secrets.token_bytes(32))
        request.session["wa_stepup"] = ch
        ids = [p["credential_id"] for p in owners.passkeys(request.state.owner["email"])]
        return JSONResponse(wa.authentication_options(settings.rp_id, ch, ids))

    @owner_route
    async def stepup_verify(request: Request):
        body = await request.json()
        ch = request.session.pop("wa_stepup", None)
        pk = owners.passkey(body.get("id", ""))
        if not ch or not pk or pk["email"] != request.state.owner["email"]:
            return JSONResponse({"error": "unknown passkey or expired challenge"}, 400)
        try:
            n = wa.verify_authentication(body, ch, settings.origin, settings.rp_id, pk["public_key_pem"], pk["sign_count"])
        except (wa.WebAuthnError, KeyError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 400)
        owners.touch_passkey(pk["credential_id"], n)
        request.session["stepup_at"] = _iso_now()
        return JSONResponse({"ok": True})

    @owner_route
    async def security(request: Request):
        return render(request, "security.html", nav="security", passkeys=owners.passkeys(request.state.owner["email"]))

    @owner_route
    async def passkey_reg_options(request: Request):
        o = request.state.owner
        if o["email"] == DEMO_OWNER:
            return JSONResponse({"error": "Passkeys are switched off on the shared demo account. "
                                          "Run Indenture locally to try them."}, 400)
        ch = wa.b64u(secrets.token_bytes(32))
        request.session["wa_reg"] = ch
        return JSONResponse(wa.registration_options(settings.rp_id, "Indenture", bytes.fromhex(o["user_id"]),
                                                    o["email"], ch, [p["credential_id"] for p in owners.passkeys(o["email"])]))

    @owner_route
    async def passkey_register(request: Request):
        body = await request.json()
        ch = request.session.pop("wa_reg", None)
        if not ch:
            return JSONResponse({"error": "challenge expired"}, 400)
        try:
            cred = wa.verify_registration(body, ch, settings.origin, settings.rp_id)
        except (wa.WebAuthnError, KeyError, ValueError) as e:
            return JSONResponse({"error": str(e)}, 400)
        owners.add_passkey(request.state.owner["email"], cred, (body.get("label") or "Passkey")[:60])
        request.session["stepup_at"] = _iso_now()
        gw._log("PASSKEY_ADDED", None, {"by": request.state.owner["email"], "label": body.get("label")})
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------ owner pages
    @owner_route
    async def dashboard(request: Request):
        return render(request, "dashboard.html", nav="home", **views.dashboard(gw, request.state.owner))

    @owner_route
    async def request_list(request: Request):
        status = request.query_params.get("status")
        rows = gw.list_requests(status=status) if status != "held" else gw.pending()
        for r in rows:
            r["what"] = _what(r)
        return render(request, "requests.html", nav="requests", rows=rows, status=status)

    @owner_route
    async def request_detail(request: Request):
        try:
            r = gw.get_request(request.path_params["rid"])
        except GatewayError:
            return render(request, "message.html", title="Not found", text="No such request.", back="/requests")
        gw.pending()   # expire stale holds first
        r = gw.get_request(r["id"])
        r["what"] = _what(r)
        if r["kind"] == "payment":
            mid = r["body"].get("method")
            m = gw.methods.get(mid, include_removed=True) if mid else None
            if m:
                r["body"]["method"] = m.label
            if r.get("result"):
                r["result"].pop("method", None)
        return render(request, "request.html", nav="requests", r=r)

    @owner_route(sensitive=True)
    async def approve(request: Request):
        r = gw.approve(request.path_params["rid"], by=request.state.owner["email"])
        flash(request, "ok", f"Approved: {r['message']}")
        return RedirectResponse(f"/requests/{r['id']}", 303)

    @owner_route
    async def decline(request: Request):
        r = gw.decline(request.path_params["rid"], by=request.state.owner["email"])
        flash(request, "ok", "Declined. Nothing was charged or traded.")
        return RedirectResponse(f"/requests/{r['id']}", 303)

    @owner_route(sensitive=True)
    async def override(request: Request):
        waive = request.state.form.getlist("waive")
        if not waive:
            raise GatewayError("tick at least one clause to waive")
        r = gw.override(request.path_params["rid"], by=request.state.owner["email"], waive=waive)
        flash(request, "ok", f"Override executed once: {r['message']}")
        return RedirectResponse(f"/requests/{r['id']}", 303)

    @owner_route(sensitive=True)
    async def retry(request: Request):
        rid = request.path_params["rid"]
        p = gw.allow_retry(rid, by=request.state.owner["email"])
        flash(request, "ok", f"Retry permitted once, up to {p['max_amount']:,.2f}, until {p['expires'][11:16]} UTC. "
                             "The assistant has been told it may redo checkout.")
        return RedirectResponse(f"/requests/{rid}", 303)

    @owner_route
    async def indenture_page(request: Request):
        versions = gw.indenture_versions()
        return render(request, "indenture.html", nav="indenture", ind=gw.indenture, version=versions[0]["version"],
                      sealed=versions[0], versions=versions, form=views.amend_form(gw.indenture))

    @owner_route(sensitive=True)
    async def amend(request: Request):
        ind = gw.indenture
        try:
            changes, said = views.read_amendments(ind, request.state.form)
            if not changes:
                flash(request, "info", "Nothing changed, so nothing was sealed.")
                return RedirectResponse("/indenture#edit", 303)
            v = gw.seal(amend_text(ind.source, changes), by=request.state.owner["email"], base=settings.indenture_dir)
        except Exception as e:  # noqa: BLE001  (a bad number, or the new version fails validation)
            flash(request, "err", f"Not sealed, nothing changed: {e}")
            return RedirectResponse("/indenture#edit", 303)
        flash(request, "ok", f"Version {v} sealed and in force. " + "; ".join(said) + ".")
        return RedirectResponse("/indenture", 303)

    @owner_route(sensitive=True)
    async def seal(request: Request):
        try:
            v = gw.seal(request.state.form.get("text", "").replace("\r\n", "\n"), by=request.state.owner["email"],
                        base=settings.indenture_dir)
        except Exception as e:  # noqa: BLE001  (IndentureError, bad TOML...)
            flash(request, "err", f"Not sealed, nothing changed: {e}")
            return RedirectResponse("/indenture#edit", 303)
        flash(request, "ok", f"Version {v} sealed and in force.")
        return RedirectResponse("/indenture", 303)

    @owner_route
    async def agents_page(request: Request):
        return render(request, "agents.html", nav="agents", agents=views.agents(gw),
                      new_token=request.session.pop("new_token", None))

    @owner_route(sensitive=True)
    async def issue_token(request: Request):
        aid = request.path_params["aid"]
        tok = gw.register_agent(aid, by=request.state.owner["email"])
        request.session["new_token"] = {"agent": aid, "token": tok}
        return RedirectResponse("/agents", 303)

    @owner_route
    async def freeze_agent(request: Request):
        gw.freeze(by=request.state.owner["email"], agent_id=request.path_params["aid"])
        flash(request, "ok", "Agent frozen.")
        return RedirectResponse("/agents", 303)

    @owner_route(sensitive=True)
    async def unfreeze_agent(request: Request):
        gw.unfreeze(by=request.state.owner["email"], agent_id=request.path_params["aid"])
        flash(request, "ok", "Agent unfrozen.")
        return RedirectResponse("/agents", 303)

    # ------------------------------------------------------------------ payment methods
    @owner_route
    async def payments_page(request: Request):
        ind = gw.indenture
        spenders = [{"id": a.id, "name": a.name, "currency": a.currency,
                     "methods": [m.to_dict() for m in gw.methods.list(a.id)]}
                    for a in ind.agents.values() if a.kind == "spending"]
        from ..payments.methods import BRANDS, KINDS
        return render(request, "payments.html", nav="payments", spenders=spenders, kinds=KINDS, brands=BRANDS)

    @owner_route(sensitive=True)
    async def payment_add(request: Request):
        f = request.state.form
        m = gw.add_payment_method(f.get("agent", ""), by=request.state.owner["email"],
                                  make_default=f.get("default") == "1", kind=f.get("kind", ""),
                                  brand=f.get("brand", ""), last4=f.get("last4", ""), email=f.get("email", ""),
                                  nickname=f.get("nickname", ""), max_per_purchase=f.get("limit", ""))
        flash(request, "ok", f"Added {m.label}{' as the default' if m.is_default else ''}. "
                             f"The agent can now pay with it; the indenture still applies to every payment.")
        return RedirectResponse("/payments", 303)

    @owner_route
    async def payment_remove(request: Request):
        m = gw.remove_payment_method(request.path_params["mid"], by=request.state.owner["email"])
        flash(request, "ok", f"Removed {m.label}. The agent can no longer pay with it.")
        return RedirectResponse("/payments", 303)

    @owner_route
    async def payment_default(request: Request):
        m = gw.make_default_method(request.path_params["mid"], by=request.state.owner["email"])
        flash(request, "ok", f"{m.label} is now the default.")
        return RedirectResponse("/payments", 303)

    @owner_route
    async def kill_page(request: Request):
        return render(request, "kill.html", nav="kill")

    @owner_route
    async def kill(request: Request):
        gw.freeze(by=request.state.owner["email"])
        flash(request, "err", "Kill switch on: card frozen, trading halted, pending approvals voided.")
        return RedirectResponse("/kill", 303)

    @owner_route(sensitive=True)
    async def unkill(request: Request):
        gw.unfreeze(by=request.state.owner["email"])
        flash(request, "ok", "Unfrozen. Agents may request again.")
        return RedirectResponse("/kill", 303)

    @owner_route
    async def ledger_page(request: Request):
        v = gw.verify_ledger() if request.query_params.get("verify") else None
        return render(request, "ledger.html", nav="ledger", entries=gw.ledger(300), verify=v)

    @owner_route
    async def ledger_export(request: Request):
        lines = "\n".join(json.dumps(e, sort_keys=True) for e in gw.ledger(None, ) [::-1])
        return Response(lines + "\n", media_type="application/x-ndjson",
                        headers={"Content-Disposition": "attachment; filename=indenture-ledger.jsonl"})

    async def docs(request: Request):
        return templates.TemplateResponse(request, "docs.html", {"request": request, "origin": settings.origin,
                                                                 "owner": owner_of(request), "csrf": csrf(request),
                                                                 "flashes": [], "broker_name": getattr(gw.broker, "name", "none")})

    # ------------------------------------------------------------------ agent API
    def agent_of(request: Request) -> str:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise GatewayError("missing bearer token")
        return gw.authenticate(auth[7:].strip())

    def api(fn):
        async def wrapper(request: Request):
            try:
                aid = agent_of(request)
            except GatewayError as e:
                return JSONResponse({"error": str(e)}, 401)
            try:
                return await fn(request, aid)
            except (GatewayError, TypeError, ValueError, KeyError) as e:
                return JSONResponse({"error": str(e)}, 400)
        return wrapper

    def public(r: dict) -> dict:
        return {k: r[k] for k in ("id", "kind", "status", "verdict", "body", "result", "created", "expires", "message")
                if k in r} | {"breaches": r["decision"]["breaches"], "notes": r["decision"]["notes"]}

    @api
    async def api_order(request: Request, aid: str):
        b = await request.json()
        o = OrderRequest(symbol=str(b["symbol"]), side=str(b["side"]), qty=float(b["qty"]),
                         limit_price=float(b["limit_price"]) if b.get("limit_price") else None,
                         reason=str(b.get("reason", ""))[:500])
        return JSONResponse(public(gw.request_order(aid, o)))

    @api
    async def api_payment(request: Request, aid: str):
        b = await request.json()
        p = PaymentRequest(payee=str(b["payee"]), amount=float(b["amount"]), currency=str(b["currency"]),
                           category=str(b.get("category", "")), payee_account=b.get("payee_account"),
                           reason=str(b.get("reason", ""))[:500], reference=str(b.get("reference", ""))[:100],
                           message=str(b.get("message", ""))[:5000], method=str(b.get("method") or "")[:40])
        return JSONResponse(public(gw.request_payment(aid, p)))

    @api
    async def api_get(request: Request, aid: str):
        r = gw.get_request(request.path_params["rid"])
        if r["agent"] != aid:
            return JSONResponse({"error": "not found"}, 404)
        r["message"] = ""
        return JSONResponse(public(r))

    @api
    async def api_messages(request: Request, aid: str):
        """What the Owner decided about this agent's requests (permits, overrides, approvals)."""
        keep = ("RETRY_PERMIT_ISSUED", "OWNER_OVERRIDE", "OWNER_APPROVED", "OWNER_DECLINED", "AGENT_FROZEN",
                "KILL_SWITCH_ON", "KILL_SWITCH_OFF", "HOLD_EXPIRED")
        out = [{"ts": e["ts"], "kind": e["kind"], **{k: v for k, v in e["body"].items() if k != "by"}}
               for e in gw.ledger(200) if e["kind"] in keep and e["agent"] in (aid, None)]
        return JSONResponse({"messages": out})

    async def health(request: Request):
        return JSONResponse({"ok": True, "indenture": gw.indenture.number, "frozen": gw.frozen(),
                             "broker": getattr(gw.broker, "name", None), "ledger": gw.verify_ledger()["ok"]})

    routes = [
        Route("/signin", signin), Route("/signin/email", signin_email, methods=["POST"]),
        Route("/signin/link", signin_link), Route("/signin/demo", signin_demo, methods=["POST"]),
        Route("/signout", signout, methods=["POST"]),
        Route("/auth/passkey/options", passkey_options, methods=["POST"]),
        Route("/auth/passkey/verify", passkey_verify, methods=["POST"]),
        Route("/auth/google", google_start), Route("/auth/google/callback", google_callback),
        Route("/stepup/options", stepup_options, methods=["POST"]), Route("/stepup/verify", stepup_verify, methods=["POST"]),
        Route("/security", security), Route("/security/passkey/options", passkey_reg_options, methods=["POST"]),
        Route("/security/passkey/register", passkey_register, methods=["POST"]),
        Route("/", dashboard), Route("/requests", request_list), Route("/requests/{rid}", request_detail),
        Route("/requests/{rid}/approve", approve, methods=["POST"]), Route("/requests/{rid}/decline", decline, methods=["POST"]),
        Route("/requests/{rid}/override", override, methods=["POST"]), Route("/requests/{rid}/retry", retry, methods=["POST"]),
        Route("/indenture", indenture_page), Route("/indenture/seal", seal, methods=["POST"]),
        Route("/indenture/amend", amend, methods=["POST"]),
        Route("/agents", agents_page), Route("/agents/{aid}/token", issue_token, methods=["POST"]),
        Route("/agents/{aid}/freeze", freeze_agent, methods=["POST"]),
        Route("/agents/{aid}/unfreeze", unfreeze_agent, methods=["POST"]),
        Route("/payments", payments_page), Route("/payments/add", payment_add, methods=["POST"]),
        Route("/payments/{mid}/remove", payment_remove, methods=["POST"]),
        Route("/payments/{mid}/default", payment_default, methods=["POST"]),
        Route("/kill", kill_page), Route("/kill", kill, methods=["POST"]), Route("/unkill", unkill, methods=["POST"]),
        Route("/ledger", ledger_page), Route("/ledger.jsonl", ledger_export), Route("/docs", docs),
        Route("/v1/health", health), Route("/v1/orders", api_order, methods=["POST"]),
        Route("/v1/payments", api_payment, methods=["POST"]), Route("/v1/requests/{rid}", api_get),
        Route("/v1/messages", api_messages),
        Mount("/static", StaticFiles(directory=str(HERE / "static")), name="static"),
    ]
    https = settings.origin.startswith("https://")
    return Starlette(routes=routes, middleware=[Middleware(SessionMiddleware, secret_key=settings.secret,
                                                           session_cookie="indenture", same_site="lax",
                                                           https_only=https, max_age=12 * 3600)])


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _send_mail(settings, to: str, link: str) -> None:
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "Your Indenture sign-in link", settings.smtp_from, to
    m.set_content(f"Sign in to Indenture:\n\n{link}\n\nThe link works once and expires in 15 minutes.")
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as s:
        s.starttls()
        if settings.smtp_user:
            s.login(settings.smtp_user, settings.smtp_password)
        s.send_message(m)
