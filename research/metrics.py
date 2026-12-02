"""Financial performance of a backtest: return, risk, drawdown, costs, turnover, bootstrap."""
from __future__ import annotations

import numpy as np
import pandas as pd

ANN = 252


def drawdown(nav: pd.Series) -> pd.Series:
    return nav / nav.cummax() - 1


def perf(nav: pd.DataFrame, trades: pd.DataFrame, spy: pd.Series) -> dict:
    v = nav["nav"]
    r = v.pct_change().dropna()
    yrs = len(r) / ANN
    cagr = (v.iloc[-1] / v.iloc[0]) ** (1 / yrs) - 1
    vol = r.std() * np.sqrt(ANN)
    down = r[r < 0].std() * np.sqrt(ANN)
    mdd = drawdown(v).min()
    s = spy.reindex(r.index).pct_change().dropna() if False else spy.pct_change().reindex(r.index)
    beta = np.cov(r, s.fillna(0))[0, 1] / s.var()
    avg_nav = v.mean()
    t = trades.copy()
    if len(t):
        t["date"] = pd.to_datetime(t["date"])
        t = t[(t["date"] >= v.index[0]) & (t["date"] <= v.index[-1])]
    traded = t["notional"].abs().sum() if len(t) else 0.0
    costs = t["cost"].sum() if len(t) else 0.0
    return {"cagr": cagr, "vol": vol, "sharpe": r.mean() / r.std() * np.sqrt(ANN), "sortino": r.mean() * ANN / down,
            "max_dd": mdd, "calmar": cagr / abs(mdd) if mdd < 0 else np.nan, "worst_day": r.min(),
            "var_99": r.quantile(0.01), "cvar_99": r[r <= r.quantile(0.01)].mean(), "beta_spy": beta,
            "turnover": traded / avg_nav / yrs, "costs_bps_yr": costs / avg_nav / yrs * 1e4,
            "avg_gross": nav["gross_pct"].mean(), "final_nav": v.iloc[-1], "days": len(r)}


def block_bootstrap_sharpe_diff(ra: pd.Series, rb: pd.Series, n: int = 2000, block: int = 21, seed: int = 7) -> dict:
    """Stationary-style circular block bootstrap of Sharpe(a) - Sharpe(b) on aligned daily returns."""
    rng = np.random.default_rng(seed)
    x = pd.concat([ra, rb], axis=1).dropna().to_numpy()
    T = len(x)
    sr = lambda m: m.mean(0) / m.std(0) * np.sqrt(ANN)  # noqa: E731
    obs = sr(x)
    diffs = []
    nb = int(np.ceil(T / block))
    for _ in range(n):
        starts = rng.integers(0, T, nb)
        idx = (starts[:, None] + np.arange(block)[None, :]).ravel()[:T] % T
        s = sr(x[idx])
        diffs.append(s[0] - s[1])
    diffs = np.array(diffs)
    return {"diff": obs[0] - obs[1], "ci_low": np.quantile(diffs, 0.025), "ci_high": np.quantile(diffs, 0.975),
            "p_le_0": float((diffs <= 0).mean())}
