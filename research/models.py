"""Market-risk forecasters, fitted walk-forward (expanding window, refit every January).

Models, from simplest to most flexible:
  ewma   RiskMetrics exponential smoothing (lambda 0.94); no fitting
  garch  GARCH(1,1), Gaussian quasi-maximum likelihood, refit yearly
  har    HAR-RV (Corsi 2009): OLS of log future vol on log 1/5/22-day realized vol
  harx   HAR-RV plus the log VIX (implied volatility)
  gbm    gradient-boosted trees (scikit-learn HistGradientBoosting) on 13 features,
         hyperparameters chosen inside each training window by time-series CV with a gap
  mlp    small neural network (two hidden layers) on the same features, same tuning scheme

No look-ahead: for test year Y the training rows end h trading days before Y's first day, so
no training target overlaps the test period (the h-day embargo), and every feature at t uses
data up to t only.
"""
from __future__ import annotations

import itertools
import warnings

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import LinearRegression
from sklearn.model_selection import TimeSeriesSplit
from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .features import ANN, FEATURES, H, HAR, HARX

SEED = 7
GBM_GRID = {"learning_rate": [0.03, 0.08], "max_leaf_nodes": [7, 15], "min_samples_leaf": [40, 100],
            "l2_regularization": [0.0, 1.0]}
MLP_GRID = {"alpha": [1e-3, 1e-1], "hidden_layer_sizes": [(16,), (32, 16)]}


# ---------------------------------------------------------------------------- ewma
def ewma_vol(r: pd.Series, lam: float = 0.94) -> pd.Series:
    r = r.fillna(0.0).to_numpy()
    v = np.empty_like(r)
    v[0] = np.var(r[:60]) if len(r) > 60 else r[0] ** 2
    for i in range(1, len(r)):
        v[i] = lam * v[i - 1] + (1 - lam) * r[i] ** 2      # uses r up to i: forecast made at close of i
    return pd.Series(np.sqrt(ANN * v), index=None)


# ---------------------------------------------------------------------------- garch(1,1)
def _garch_filter(x, w, a, b):
    v = np.empty_like(x)
    v[0] = np.var(x)
    for i in range(1, len(x)):
        v[i] = w + a * x[i - 1] ** 2 + b * v[i - 1]
    return v


def garch_fit(r: np.ndarray) -> tuple[float, float, float]:
    x = (r - r.mean()) * 100
    var0 = np.var(x)

    def nll(p):
        w, a, b = p
        if w <= 0 or a < 0 or b < 0 or a + b >= 0.999:
            return 1e12
        v = _garch_filter(x, w, a, b)
        return 0.5 * np.sum(np.log(v) + x ** 2 / v)

    best = None
    for a0, b0 in [(0.08, 0.9), (0.05, 0.93), (0.12, 0.85)]:
        res = minimize(nll, [var0 * (1 - a0 - b0), a0, b0], method="Nelder-Mead",
                       options={"maxiter": 4000, "xatol": 1e-7, "fatol": 1e-7})
        if best is None or res.fun < best.fun:
            best = res
    return tuple(best.x)


def garch_forecast(r: pd.Series, params, h: int = H) -> np.ndarray:
    """Average variance over t+1..t+h given data up to t, annualised vol."""
    w, a, b = params
    mu = r.mean()
    x = (r.fillna(0.0).to_numpy() - mu) * 100
    v = _garch_filter(x, w, a, b)
    v_next = w + a * x ** 2 + b * v                               # sigma^2_{t+1} known at t
    pers = a + b
    lr = w / (1 - pers)
    k = np.arange(h)
    path = lr + np.outer(v_next - lr, pers ** k)                  # sigma^2_{t+1..t+h}
    return np.sqrt(ANN * path.mean(axis=1)) / 100


# ---------------------------------------------------------------------------- tuning helper
def _tune(make, grid: dict, X: np.ndarray, y: np.ndarray, h: int) -> dict:
    keys = list(grid)
    best, best_err = None, np.inf
    cv = TimeSeriesSplit(n_splits=4, gap=h)
    for combo in itertools.product(*grid.values()):
        params = dict(zip(keys, combo))
        errs = []
        for tr, va in cv.split(X):
            m = make(params).fit(X[tr], y[tr])
            errs.append(np.sqrt(np.mean((m.predict(X[va]) - y[va]) ** 2)))
        if np.mean(errs) < best_err:
            best, best_err = params, float(np.mean(errs))
    return best | {"_cv_rmse": best_err}


def make_gbm(p):
    return HistGradientBoostingRegressor(max_iter=400, early_stopping=False, random_state=SEED,
                                         **{k: v for k, v in p.items() if not k.startswith("_")})


def make_mlp(p):
    return make_pipeline(StandardScaler(), MLPRegressor(max_iter=600, early_stopping=True, random_state=SEED,
                                                        learning_rate_init=1e-3,
                                                        **{k: v for k, v in p.items() if not k.startswith("_")}))


# ---------------------------------------------------------------------------- walk-forward
def walk_forward(X: pd.DataFrame, first_year: int = 2012, last_year: int = 2025, h: int = H,
                 log=print) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (forecasts, tuning log). Forecasts are annualised vol for each date and model."""
    ylog = np.log(X["y"])
    ewma = ewma_vol(X["spy_r"]).set_axis(X.index)
    out, tuning = [], []
    for year in range(first_year, last_year + 1):
        test = X.index[X.index.year == year]
        if len(test) == 0:
            continue
        pos0 = X.index.get_loc(test[0])
        train = X.iloc[: max(0, pos0 - h)]                          # h-day embargo before the test year
        train = train[train["y"].notna()]
        Xtr, ytr = train[FEATURES].to_numpy(), np.log(train["y"]).to_numpy()
        Xte = X.loc[test, FEATURES].to_numpy()
        f = pd.DataFrame(index=test)
        f["y"] = X.loc[test, "y"]
        f["ewma"] = ewma.loc[test]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            gp = garch_fit(X["spy_r"].iloc[: pos0 - h].dropna().to_numpy())
        f["garch"] = garch_forecast(X["spy_r"].iloc[: X.index.get_loc(test[-1]) + 1], gp, h)[-len(test):]
        for name, cols in (("har", HAR), ("harx", HARX)):
            m = LinearRegression().fit(train[cols], ytr)
            f[name] = np.exp(m.predict(X.loc[test, cols]))
        gbm_p = _tune(make_gbm, GBM_GRID, Xtr, ytr, h)
        gbm = make_gbm(gbm_p).fit(Xtr, ytr)
        f["gbm"] = np.exp(gbm.predict(Xte))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            mlp_p = _tune(make_mlp, MLP_GRID, Xtr, ytr, h)
            mlp = make_mlp(mlp_p).fit(Xtr, ytr)
        f["mlp"] = np.exp(mlp.predict(Xte))
        out.append(f)
        tuning.append({"year": year, "train_rows": len(train), "train_end": f"{train.index[-1]:%Y-%m-%d}",
                       "garch_omega": gp[0], "garch_alpha": gp[1], "garch_beta": gp[2],
                       **{f"gbm_{k}": v for k, v in gbm_p.items()}, **{f"mlp_{k}": str(v) for k, v in mlp_p.items()}})
        log(f"  {year}: trained on {len(train)} days to {train.index[-1]:%Y-%m-%d}; "
            f"GBM {gbm_p}; GARCH a+b={gp[1] + gp[2]:.3f}")
    return pd.concat(out), pd.DataFrame(tuning)


def final_gbm(X: pd.DataFrame, h: int = H):
    """GBM tuned and fitted on all labelled history: used for today's live forecast."""
    train = X[X["y"].notna()]
    Xtr, ytr = train[FEATURES].to_numpy(), np.log(train["y"]).to_numpy()
    p = _tune(make_gbm, GBM_GRID, Xtr, ytr, h)
    return make_gbm(p).fit(Xtr, ytr), p
