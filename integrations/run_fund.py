"""Run your fund's daily step through Indenture, recorded in the same database as the web app.

    python -m integrations.run_fund                  # latest closed trading day (needs internet: Yahoo)
    python -m integrations.run_fund --replay 60      # the last 60 days from the cached data, offline

The fund repository is used unchanged (FUND_REPO, default ../Jayesh_hedge-fund-agent-eval).
Its paper book for this mode lives in var/fund_state/, separate from the live fund that GitHub
Actions runs, so the two never interfere. Every order appears in the Indenture web app
(Requests, Ledger) and the dashboard shows the book (start the app with BROKER=fund).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from indenture.config import load  # noqa: E402
from indenture.risk import RiskFeed  # noqa: E402
from research.backtest import fund_repo  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay", type=int, default=0, help="replay the last N cached days instead of today")
    a = ap.parse_args(argv)
    repo = fund_repo()
    from fund.engine import dataguard
    from fund.engine.analyst import make_analyst
    from fund.engine.data import MarketContext, Prices, live_context, load_prices
    from fund.engine.day import run_day
    from fund.engine.ledger import Ledger
    from fund.engine.policy import load_limit_policy, load_rules
    from fund.engine.universe import BENCHMARK, UNIVERSE

    from integrations.fund_gate import AGENT, FundGate

    s = load()
    rules = load_rules(repo / "fund" / "policy" / "standing_rules.json")
    policy_path = repo / "fund" / "policy" / "limit_policy.json"
    if a.replay:
        from research import data
        d = data.load()
        prices = Prices(d["close"], d["adj"], d["volume"], "yahoo (cached)")
        dates, mode = prices.dates[-a.replay:], "replay"
        ctx = MarketContext(point_in_time=False, confirm_close=lambda t, dt: float(d["close"].at[dt, t])
                            if t in d["close"].columns and d["close"].at[dt, t] == d["close"].at[dt, t] else None)
    else:
        from datetime import datetime, timezone
        prices = load_prices(list(UNIVERSE) + [BENCHMARK])
        prices, _ = dataguard.prepare_live(prices, datetime.now(timezone.utc), load_limit_policy(policy_path)["data"])
        dates, mode, ctx = prices.dates[-1:], "live", live_context()
    ledger = Ledger.load(s.var / "fund_state", capital=float(rules["starting_capital"]))
    feed = RiskFeed(s.var / "risk_today.json")
    # Share the app's database and sealed indenture: requests and ledger entries show up in the web app.
    from indenture.gateway import Gateway
    from integrations.fund_gate import LedgerBroker
    gw = Gateway(s.db, broker=LedgerBroker(ledger, prices.close, float(rules["transaction_cost_bps"])),
                 risk=feed, base=s.indenture_dir)
    if gw._indenture is None:
        print("No indenture sealed yet: run `python -m indenture init --email you@example.com` first.")
        return 1
    gate = FundGate.on_gateway(ledger, gw)
    if mode == "replay":
        gw.clock = gate._clock
    gate.attach()
    analyst = make_analyst(mode)
    for date in dates:
        gate.set_date(pd.Timestamp(date))
        rep = run_day(ledger, prices, date, UNIVERSE, policy_path, rules, {}, analyst, mode, ctx, None)
        gate.end_of_day(date)
        if rep:
            print(f"{date:%Y-%m-%d} NAV {ledger.nav_value:,.0f} · requests {gate.stats.requested} · "
                  f"executed {gate.stats.executed} · blocked {len(gate.stats.blocked)} · trims {gate.stats.trims}")
    ledger.save()
    for b in gate.stats.blocked[-10:]:
        print(f"  blocked {b['date']} {b['order']}: {b['why'][:120]}")
    print(f"Book saved to {s.var / 'fund_state'}; decisions are in the web app (Requests, Ledger). Agent: {AGENT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
