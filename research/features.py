"""Features and target for the market-risk forecast.

Target at date t: realized volatility of SPY over the NEXT h trading days (t+1 ... t+h),
annualised, from daily log returns of the adjusted close. Every feature uses data up to and
including the close of t only, the same information the fund has when it trades at t's close.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

H = 5          # forecast horizon in trading days
ANN = 252


def log_returns(adj: pd.DataFrame) -> pd.DataFrame:
    return np.log(adj).diff()


def realized_vol(r: pd.Series, w: int) -> pd.Series:
    return np.sqrt(ANN * (r ** 2).rolling(w).mean())


def target(spy_r: pd.Series, h: int = H) -> pd.Series:
    """Forward realized vol over t+1..t+h (NaN for the last h days)."""
    fwd = (spy_r ** 2).rolling(h).mean().shift(-h)
    return np.sqrt(ANN * fwd)


def build(d: dict, h: int = H) -> pd.DataFrame:
    adj, vix = d["adj"], d["vix"]
    r = log_returns(adj)
    spy = r["SPY"]
    stocks = r.drop(columns=["SPY"])
    X = pd.DataFrame(index=adj.index)
    eps = 1e-4
    for w in (1, 5, 22, 66):
        X[f"log_rv_{w}"] = np.log(realized_vol(spy, w) + eps)
    down = spy.clip(upper=0)
    X["log_rv_down_22"] = np.log(np.sqrt(ANN * (down ** 2).rolling(22).mean()) + eps)
    X["log_vix"] = np.log(vix)
    X["vix_chg_5"] = np.log(vix).diff(5)
    X["vrp"] = np.log(vix / 100) - np.log(realized_vol(spy, 22) + eps)         # implied minus realized
    X["ret_5"] = spy.rolling(5).sum()
    X["ret_22"] = spy.rolling(22).sum()
    px = adj["SPY"]
    X["drawdown_252"] = px / px.rolling(252, min_periods=60).max() - 1
    X["dispersion_22"] = stocks.std(axis=1).rolling(22).mean()
    ew = stocks.mean(axis=1)
    avg_var = (stocks ** 2).rolling(22).mean().mean(axis=1)
    X["avg_corr_22"] = ((ew ** 2).rolling(22).mean() / avg_var).clip(0, 1)     # share of variance that is common
    X["y"] = target(spy, h)
    X["rv_22"] = realized_vol(spy, 22)
    X["spy_r"] = spy
    return X.dropna(subset=[c for c in X.columns if c not in ("y",)])


FEATURES = ["log_rv_1", "log_rv_5", "log_rv_22", "log_rv_66", "log_rv_down_22", "log_vix", "vix_chg_5",
            "vrp", "ret_5", "ret_22", "drawdown_252", "dispersion_22", "avg_corr_22"]
HAR = ["log_rv_1", "log_rv_5", "log_rv_22"]
HARX = HAR + ["log_vix"]
