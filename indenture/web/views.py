"""Data for the pages: headroom per covenant, agent cards, plain-English covenant text."""
from __future__ import annotations

from datetime import datetime

from ..core.covenants import Covenant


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
