"""Turn a volatility forecast into Indenture's risk multiplier.

    tau_t = k x median of SPY 22-day realized vol over the trailing 3 years (data up to t)
    m_t   = min(1, tau_t / forecast_t)              (never above 1: the model can only tighten)
    cap_t = max(floor, ceiling x m_t)               (covenant §4.03, risk_scaled_gross)

k and floor are chosen on the 2012-2017 validation period only.
"""
from __future__ import annotations

import pandas as pd

LOOKBACK = 756


def tau(rv_22: pd.Series, k: float) -> pd.Series:
    return k * rv_22.rolling(LOOKBACK, min_periods=252).median()


def multiplier(forecast: pd.Series, rv_22: pd.Series, k: float) -> pd.Series:
    t = tau(rv_22, k).reindex(forecast.index)
    return (t / forecast).clip(upper=1.0).fillna(1.0)
