"""Forecast accuracy: log-vol RMSE/MAE, QLIKE, Mincer-Zarnowitz R2, Diebold-Mariano tests."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import stats

MODELS = ["ewma", "garch", "har", "harx", "gbm", "mlp"]


def qlike(y: np.ndarray, f: np.ndarray) -> np.ndarray:
    r = (y ** 2) / (f ** 2)
    return r - np.log(r) - 1


def mz_r2(y, f) -> float:
    a, b = np.log(y), np.log(f)
    return float(np.corrcoef(a, b)[0, 1] ** 2)


def dm_test(la: np.ndarray, lb: np.ndarray, lag: int) -> tuple[float, float]:
    """Diebold-Mariano with Newey-West variance (lag = horizon - 1 for overlapping targets).
    Negative statistic: model a has lower loss than b."""
    d = la - lb
    n = len(d)
    dc = d - d.mean()
    gamma = [np.dot(dc[k:], dc[: n - k]) / n for k in range(lag + 1)]
    var = gamma[0] + 2 * sum((1 - k / (lag + 1)) * gamma[k] for k in range(1, lag + 1))
    t = d.mean() / np.sqrt(var / n)
    return float(t), float(2 * (1 - stats.norm.cdf(abs(t))))


def table(f: pd.DataFrame, h: int, models=MODELS, ref="harx") -> pd.DataFrame:
    f = f.dropna(subset=["y"])
    y = f["y"].to_numpy()
    rows = []
    for m in models:
        p = f[m].to_numpy()
        se = (np.log(p) - np.log(y)) ** 2
        se_ref = (np.log(f[ref].to_numpy()) - np.log(y)) ** 2
        se_ewma = (np.log(f["ewma"].to_numpy()) - np.log(y)) ** 2
        dm_r = dm_test(se, se_ref, h - 1) if m != ref else (np.nan, np.nan)
        dm_e = dm_test(se, se_ewma, h - 1) if m != "ewma" else (np.nan, np.nan)
        rows.append({"model": m, "rmse_log": np.sqrt(se.mean()), "mae_log": np.abs(np.log(p) - np.log(y)).mean(),
                     "qlike": qlike(y, p).mean(), "mz_r2": mz_r2(y, p), "bias_log": (np.log(p) - np.log(y)).mean(),
                     f"dm_vs_{ref}": dm_r[0], f"p_vs_{ref}": dm_r[1], "dm_vs_ewma": dm_e[0], "p_vs_ewma": dm_e[1]})
    return pd.DataFrame(rows).set_index("model")
