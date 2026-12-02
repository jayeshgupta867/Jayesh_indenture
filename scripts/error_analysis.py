"""Error analysis for the manuscript: when does the fund earn its returns, relative to market risk?

    python scripts/error_analysis.py   -> results/error_analysis.csv
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

R = ROOT / "results"
f = pd.read_csv(R / "forecasts.csv", index_col=0, parse_dates=True)
alone = pd.read_csv(R / "backtests" / "test_alone_nav.csv", index_col=0, parse_dates=True)["nav"].pct_change()
gbm = pd.read_csv(R / "backtests" / "test_gbm_nav.csv", index_col=0, parse_dates=True)["nav"].pct_change()
# the forecast made at t's close governs the return earned from t to t+1
df = pd.DataFrame({"fc": f["gbm"], "realized_next5": f["y"], "alone": alone.shift(-1), "gbm": gbm.shift(-1)}).dropna()
df["quintile"] = pd.qcut(df["fc"], 5, labels=["Q1 calmest", "Q2", "Q3", "Q4", "Q5 most turbulent"])
g = df.groupby("quintile", observed=True)
out = pd.DataFrame({
    "days": g.size(),
    "forecast_vol": g["fc"].mean(),
    "fund_alone_return_ann": g["alone"].mean() * 252,
    "fund_alone_vol_ann": g["alone"].std() * np.sqrt(252),
    "fund_alone_sharpe": g["alone"].mean() / g["alone"].std() * np.sqrt(252),
    "behind_indenture_return_ann": g["gbm"].mean() * 252,
})
out.index.name = "GBM forecast quintile (2018-2025)"
out.to_csv(R / "error_analysis.csv", float_format="%.4f")
print(out.round(3).to_string())
c = df["alone"].corr(df["realized_next5"])
print(f"\ncorr(fund return t+1, realized SPY vol next 5d) = {c:.3f}")
