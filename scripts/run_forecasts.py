"""Step 1 of the study: build features, fit every forecaster walk-forward, score them.

    python scripts/run_forecasts.py

Writes results/forecasts.csv, results/forecast_metrics*.csv, results/tuning.csv and
results/gbm_importance.csv. Deterministic (fixed seeds); takes a few minutes.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from sklearn.inspection import permutation_importance  # noqa: E402

from research import data, evaluate, features, models  # noqa: E402

OUT = ROOT / "results"


def main() -> int:
    OUT.mkdir(exist_ok=True)
    t0 = time.time()
    d = data.load()
    X = features.build(d)
    print(f"Features: {len(X)} days, {X.index[0]:%Y-%m-%d} to {X.index[-1]:%Y-%m-%d}; horizon {features.H} days")
    f, tuning = models.walk_forward(X)
    f.to_csv(OUT / "forecasts.csv", float_format="%.6f")
    tuning.to_csv(OUT / "tuning.csv", index=False)
    full = evaluate.table(f, features.H)
    test = evaluate.table(f[f.index >= "2018-01-01"], features.H)
    vix = d["vix"].reindex(f.index)
    hi = evaluate.table(f[vix > vix.quantile(0.8)], features.H)
    full.to_csv(OUT / "forecast_metrics_2012_2025.csv", float_format="%.4f")
    test.to_csv(OUT / "forecast_metrics_2018_2025.csv", float_format="%.4f")
    hi.to_csv(OUT / "forecast_metrics_high_vix.csv", float_format="%.4f")
    print("\nOut-of-sample 2012-2025:\n", full.round(3).to_string())
    print("\nOut-of-sample 2018-2025:\n", test.round(3).to_string())
    # interpretability: permutation importance of the final-year GBM on its own last training years
    train = X[(X["y"].notna()) & (X.index < "2025-01-01")]
    gbm, p = models.final_gbm(train)
    recent = train[train.index >= "2020-01-01"]
    imp = permutation_importance(gbm, recent[features.FEATURES].to_numpy(), np.log(recent["y"]).to_numpy(),
                                 n_repeats=10, random_state=models.SEED, scoring="neg_root_mean_squared_error")
    pd.DataFrame({"feature": features.FEATURES, "importance": imp.importances_mean, "std": imp.importances_std}) \
        .sort_values("importance", ascending=False).to_csv(OUT / "gbm_importance.csv", index=False, float_format="%.5f")
    print(f"\nDone in {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
