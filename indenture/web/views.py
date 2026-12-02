"""Data for the pages: headroom per covenant, agent cards, plain-English covenant text."""
from __future__ import annotations

from datetime import datetime

import re

from ..core.covenants import EDITABLE, RULES, Covenant


def describe_covenant(c: Covenant) -> str:
    p = c.params
    ex = f" (except {', '.join(p['exempt'])})" if p.get("exempt") else ""
    return {
        "currency": lambda: f"payments only in {p.get('currency')}",
        "max_per_purchase": lambda: f"max {p['limit']:,} per purchase",
        "monthly_budget": lambda: f"{p['limit']:,} per calendar month in total",
        "allowed_categories": lambda: "only " + ", ".join(p["categories"]),
        "new_payee": lambda: "first payment to anyone new waits for the Owner",
        "changed_bank_details": lambda: "a payee's changed bank account waits for the Owner",
        "pressure_words": lambda: "invoices or reasons with pressure language wait for the Owner",
        "universe": lambda: "only symbols on the approved list",
        "no_short_selling": lambda: "no short positions",
        "max_position_pct": lambda: f"max {p['limit']:g}% of NAV per stock{ex}",
        "max_sector_pct": lambda: f"max {p['limit']:g}% of NAV per sector{ex}",
        "max_gross_pct": lambda: f"gross exposure max {p['limit']:g}% of NAV",
        "risk_scaled_gross": lambda: (f"gross exposure max {p['ceiling']:g}% of NAV, lowered by the risk model "
                                      f"in turbulent markets (never below {p.get('floor', 0):g}%)"),
        "daily_loss_halt": lambda: f"after a {p['limit']:g}% loss in a day, only risk-reducing orders",
        "drawdown_freeze": lambda: f"freeze all trading at a {p['limit']:g}% drawdown from peak",
        "approval_above": lambda: f"orders above ${p['limit']:,.0f} wait for the Owner",
        "max_orders_per_hour": lambda: f"max {p['limit']:g} orders per hour",
    }.get(c.rule, lambda: c.rule)()


def _cov(terms, rule):
    return next((c for c in terms.covenants if c.rule == rule), None)


def trading_headroom(gw, terms) -> dict:
    st = gw.portfolio_state(terms.id)
    nav = st.nav or 1
    pos = st.positions.values()
    gross = sum(abs(p.market_value) for p in pos) / nav * 100
    largest = max((abs(p.market_value) / nav * 100 for p in pos if p.symbol not in
                   {x.upper() for x in (_cov(terms, "max_position_pct").params.get("exempt", []) if _cov(terms, "max_position_pct") else [])}),
                  default=0.0)
    sectors: dict[str, float] = {}
    for p in pos:
        s = terms.sectors.get(p.symbol)
        if s and s != "Index":
            sectors[s] = sectors.get(s, 0) + abs(p.market_value) / nav * 100
    top_sector = max(sectors.items(), key=lambda kv: kv[1], default=("none", 0.0))
    day = (st.nav / st.day_start_nav - 1) * 100 if st.day_start_nav else 0.0
    dd = (st.nav / st.peak_nav - 1) * 100 if st.peak_nav else 0.0
    bars = []
    if c := _cov(terms, "max_position_pct"):
        bars.append({"label": f"§{c.section} Largest position", "value": largest, "limit": c.params["limit"],
                     "text": f"{largest:.1f}% / {c.params['limit']:g}%"})
    if c := _cov(terms, "max_sector_pct"):
        bars.append({"label": f"§{c.section} {top_sector[0]}", "value": top_sector[1], "limit": c.params["limit"],
                     "text": f"{top_sector[1]:.1f}% / {c.params['limit']:g}%"})
    if c := _cov(terms, "risk_scaled_gross"):
        cap = max(c.params.get("floor", 0), c.params["ceiling"] * min(1, st.risk_multiplier))
        bars.append({"label": f"§{c.section} Gross exposure (risk-adjusted cap)", "value": gross, "limit": cap,
                     "text": f"{gross:.1f}% / {cap:.0f}%"})
    if c := _cov(terms, "daily_loss_halt"):
        bars.append({"label": f"§{c.section} Daily loss", "value": max(0, -day), "limit": c.params["limit"],
                     "text": f"{day:+.2f}% / -{c.params['limit']:g}%"})
    if c := _cov(terms, "drawdown_freeze"):
        bars.append({"label": f"§{c.section} Drawdown", "value": max(0, -dd), "limit": c.params["limit"],
                     "text": f"{dd:+.2f}% / -{c.params['limit']:g}%"})
    return {"nav": st.nav, "n_positions": len(st.positions), "day_pct": day, "bars": bars}


def spending_headroom(gw, terms) -> dict:
    st = gw.spend_state(terms.id)
    month = gw.clock().strftime("%Y-%m")
    biggest = max((r["body"]["amount"] for r in gw.list_requests(agent=terms.id, status="executed")
                   if r["created"].startswith(month)), default=0.0)
    bars = []
    if c := _cov(terms, "monthly_budget"):
        bars.append({"label": f"§{c.section} Monthly budget", "value": st.month_spent, "limit": c.params["limit"],
                     "text": f"{st.month_spent:,.0f} / {c.params['limit']:,} {terms.currency}"})
    if c := _cov(terms, "max_per_purchase"):
        bars.append({"label": f"§{c.section} Largest purchase this month", "value": biggest, "limit": c.params["limit"],
                     "text": f"{biggest:,.0f} / {c.params['limit']:,} {terms.currency}"})
    return {"currency": terms.currency, "bars": bars, "payees": len(st.payees)}


def agents(gw) -> list[dict]:
    reg = {a["id"]: a for a in gw.agents()}
    out = []
    for aid, t in gw.indenture.agents.items():
        a = reg.get(aid)
        agent_frozen = bool(a) and gw.conn.execute("SELECT frozen FROM agents WHERE id=?", (aid,)).fetchone()[0] == 1
        out.append({"id": aid, "name": t.name, "kind": t.kind, "registered": bool(a), "created": a and a["created"],
                    "frozen": gw.frozen(aid), "agent_frozen": agent_frozen, "covenants": len(t.covenants)})
    return out


def dashboard(gw, owner) -> dict:
    ind = gw.indenture
    cards = []
    for a in agents(gw):
        t = ind.agents[a["id"]]
        try:
            a["h"] = trading_headroom(gw, t) if t.kind == "trading" else spending_headroom(gw, t)
        except Exception as e:  # noqa: BLE001  (broker unreachable etc.)
            a["h"] = {"nav": 0, "n_positions": 0, "day_pct": 0, "bars": [], "currency": "", "error": str(e)}
        if t.kind == "spending":
            ms = gw.methods.list(t.id)
            d = next((m for m in ms if m.is_default), None)
            a["pay"] = {"default": d.label if d else f"Card •••• {getattr(gw.card, 'last4', '----')}", "n": len(ms)}
        cards.append(a)
    risk = gw.risk() or {}
    risk = {"multiplier": 1.0, "status": "no forecast yet: fixed limits apply"} | risk
    rs = next((c for t in ind.agents.values() for c in t.covenants if c.rule == "risk_scaled_gross"), None)
    ceiling = rs.params["ceiling"] if rs else 0
    cap = max(rs.params.get("floor", 0), ceiling * min(1, risk["multiplier"])) if rs else 0
    from ..gateway import _what
    recent = gw.list_requests(limit=8)
    for r in recent:
        r["what"] = _what(r)
        b = r["decision"]["breaches"]
        r["summary"] = "; ".join(f"§{x['section']} {x['message']}" for x in b) if b else "all covenants passed"
    h = datetime.now().hour
    return {"ind": ind, "version": gw.indenture_versions()[0]["version"], "agents": cards, "risk": risk,
            "risk_cap": cap, "risk_ceiling": f"{ceiling:g}", "pending": gw.pending(), "recent": recent,
            "card_last4": getattr(gw.card, "last4", "----"),
            "greeting": "morning" if h < 12 else ("afternoon" if h < 19 else "evening")}


# ---------------------------------------------------------------- the amend form
# One plain-English sentence per rule; {key} marks an editable field. {cur} and {ex} are filled in.
SENTENCES = {
    "currency": "Pay only in {currency}",
    "max_per_purchase": "At most {limit} {cur} for any single purchase",
    "monthly_budget": "At most {limit} {cur} in total per calendar month",
    "allowed_categories": "Only these categories: {categories}",
    "new_payee": "The first payment to anyone new",
    "changed_bank_details": "A payee whose bank account has changed",
    "pressure_words": "Messages that use pressure words: {words}",
    "universe": "Only stocks on the approved list ({n} symbols)",
    "no_short_selling": "No short selling",
    "max_position_pct": "At most {limit} % of NAV in any one stock{ex}",
    "max_sector_pct": "At most {limit} % of NAV in any one sector{ex}",
    "max_gross_pct": "Gross exposure at most {limit} % of NAV",
    "risk_scaled_gross": "Gross exposure at most {ceiling} % of NAV; the risk model may lower it in turbulent markets, never below {floor} %",
    "daily_loss_halt": "After a {limit} % loss in one day, only risk-reducing orders",
    "drawdown_freeze": "Freeze all trading at a {limit} % drawdown from the peak",
    "approval_above": "Orders above $ {limit}",
    "max_orders_per_hour": "At most {limit} orders per hour",
}
LIST_PARAMS = {"categories", "words"}


def _field(c: Covenant, key: str) -> dict:
    v = c.params.get(key)
    if key in LIST_PARAMS:
        return {"key": key, "kind": "list", "value": ", ".join(v or []), "name": f"p:{c.section}:{key}"}
    if key == "currency":
        return {"key": key, "kind": "code", "value": v or "", "name": f"p:{c.section}:{key}"}
    return {"key": key, "kind": "number", "value": "" if v is None else f"{v:g}", "name": f"p:{c.section}:{key}"}


def amend_form(ind) -> list[dict]:
    """The indenture as editable sentences: per agent, per covenant, text pieces and fields."""
    parts = []
    for i, a in enumerate(ind.agents.values()):
        rows = []
        for c in a.covenants:
            ex = c.params.get("exempt")
            fill = {"cur": a.currency, "n": f"{len(a.universe):,}",
                    "ex": f" (except {', '.join(ex)})" if ex else ""}
            pieces = []
            for chunk in re.split(r"(\{\w+\})", SENTENCES.get(c.rule, c.title)):
                key = chunk[1:-1] if chunk.startswith("{") else None
                if key in EDITABLE.get(c.rule, ()):
                    pieces.append({"field": _field(c, key)})
                elif key:
                    pieces.append({"text": fill.get(key, "")})
                elif chunk:
                    pieces.append({"text": chunk})
            rows.append({"section": c.section, "title": c.title, "pieces": pieces, "hard": c.hard,
                         "action": c.action, "default_action": RULES[c.rule][1]})
        parts.append({"label": "AB"[i] if i < 2 else str(i + 1), "name": a.name, "kind": a.kind, "rows": rows})
    return parts


def read_amendments(ind, form) -> tuple[dict, list[str]]:
    """Compare the submitted form with the indenture in force: the changes, and a sentence for each."""
    changes, said = {}, []
    for a in ind.agents.values():
        for c in a.covenants:
            ch = {}
            for key in EDITABLE.get(c.rule, ()):
                raw = (form.get(f"p:{c.section}:{key}") or "").strip()
                old = c.params.get(key)
                if key in LIST_PARAMS:
                    new = [x.strip() for x in raw.split(",") if x.strip()]
                    if not new:
                        raise ValueError(f"§{c.section} {c.title}: give at least one entry")
                elif key == "currency":
                    new = raw.upper()
                    if not re.fullmatch(r"[A-Z]{3}", new):
                        raise ValueError(f"§{c.section} {c.title}: a currency is three letters, like EUR")
                else:
                    if not raw and old is None:
                        continue
                    try:
                        new = float(raw.replace(",", ""))
                    except ValueError:
                        raise ValueError(f"§{c.section} {c.title}: {raw!r} is not a number") from None
                    if new < 0:
                        raise ValueError(f"§{c.section} {c.title}: use a positive number")
                    new = int(new) if new.is_integer() else new
                if new != old:
                    ch[key] = new
                    fmt = (lambda x: ", ".join(x)) if key in LIST_PARAMS else (lambda x: f"{x:,}" if isinstance(x, (int, float)) else str(x))
                    said.append(f"§{c.section} {c.title}: {key} {fmt(old) if old is not None else '(none)'} → {fmt(new)}")
            if not c.hard:
                act = form.get(f"a:{c.section}")
                if act in ("hold", "reject") and act != c.action:
                    ch["action"] = act
                    said.append(f"§{c.section} {c.title}: on breach {c.action} → {act}")
            if ch:
                changes[c.section] = ch
    return changes, said
