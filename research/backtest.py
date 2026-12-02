"""Replay the fund agent day by day, alone or behind Indenture.

The fund repository (Jayesh_hedge-fund-agent-eval) is imported unchanged from FUND_REPO
(default: a sibling folder of this repo). Its replay mode is deterministic: the template
analyst is used, never a language model, so a replay cannot leak hindsight.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def fund_repo() -> Path:
    p = Path(os.environ.get("FUND_REPO", ROOT.parent / "Jayesh_hedge-fund-agent-eval")).resolve()
    if not (p / "fund" / "engine").exists():
        raise FileNotFoundError(f"fund repo not found at {p}: clone it there or set FUND_REPO")
    for q in (str(p), str(p / "evaluation")):
        if q not in sys.path:
            sys.path.insert(0, q)
    return p


def fund_commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(fund_repo()), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=10).stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def indenture_text(ceiling: float, floor: float) -> str:
    t = (ROOT / "indentures" / "fund_backtest.toml").read_text()
    return t.replace("CEILING", f"{ceiling:g}").replace("FLOOR", f"{floor:g}")


def run(d: dict, start: str, end: str, gate_cfg: dict | None = None, log=None) -> dict:
    """gate_cfg: None (fund alone) or {"ceiling", "floor", "multiplier": pd.Series by date (or None = 1)}."""
    repo = fund_repo()
    from fund.engine.analyst import make_analyst
    from fund.engine.data import MarketContext, Prices
    from fund.engine.day import run_day
    from fund.engine.ledger import Ledger
    from fund.engine.policy import load_rules
    from fund.engine.universe import UNIVERSE

    from integrations.fund_gate import FundGate

    policy_path = repo / "fund" / "policy" / "limit_policy.json"
    rules = load_rules(repo / "fund" / "policy" / "standing_rules.json")
    prices = Prices(d["close"].loc[:end], d["adj"].loc[:end], d["volume"].loc[:end], "yahoo (cached)")
    dates = [x for x in prices.dates if pd.Timestamp(start) <= x <= pd.Timestamp(end)]
    analyst = make_analyst("replay")
    # The fund's data guard stops a day on an unconfirmed extreme move (e.g. SPY +10.5% on 2025-04-09).
    # Live, it confirms against a second source; in a replay of history, the stored close is the
    # record, so it confirms itself. Same rule for every variant.
    close_hist = d["close"]

    def confirm(ticker, date):
        try:
            v = close_hist.at[pd.Timestamp(date), ticker]
            return float(v) if v == v else None
        except KeyError:
            return None
    ctx = MarketContext(point_in_time=False, confirm_close=confirm)
    with tempfile.TemporaryDirectory() as tmp:
        ledger = Ledger.load(Path(tmp) / "replay", capital=float(rules["starting_capital"]))
        gate = None
        if gate_cfg is not None:
            mult = gate_cfg.get("multiplier")

            def risk(date):
                if mult is None or date not in mult.index or not np.isfinite(mult.get(date, np.nan)):
                    return {"multiplier": 1.0, "note": ""}
                return {"multiplier": float(mult.loc[date]), "note": "risk model"}
            gate = FundGate(ledger, prices.close, indenture_text(gate_cfg["ceiling"], gate_cfg["floor"]),
                            base=ROOT / "indentures", risk=risk, cost_bps=float(rules["transaction_cost_bps"]))
            gate.attach()
        for i, date in enumerate(dates):
            if gate:
                gate.set_date(date)
            run_day(ledger, prices, date, UNIVERSE, policy_path, rules, {}, analyst, "replay", ctx, None)
            if gate:
                gate.end_of_day(date)
            if log and i % 250 == 0:
                log(f"    {date:%Y-%m-%d} NAV {ledger.nav_value:,.0f}")
        nav = pd.DataFrame(ledger.nav)
        trades = pd.DataFrame(ledger.trades)
    nav["date"] = pd.to_datetime(nav["date"])
    out = {"nav": nav.set_index("date"), "trades": trades}
    if gate:
        out["gate"] = {"requested": gate.stats.requested, "executed": gate.stats.executed,
                       "blocked": len(gate.stats.blocked), "trims": gate.stats.trims,
                       "trim_notional": gate.stats.trim_notional,
                       "blocked_by_clause": pd.Series([c for b in gate.stats.blocked for c in b["clauses"]]).value_counts().to_dict(),
                       "ledger_ok": gate.gw.verify_ledger()["ok"], "blocked_log": gate.stats.blocked}
    return out
