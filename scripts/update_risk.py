"""Today's risk forecast for the gateway: writes var/risk_today.json.

    python scripts/update_risk.py              # refresh the data from Yahoo, then forecast (needs internet)
    python scripts/update_risk.py --offline    # forecast from the cached data/ as it is
    python scripts/update_risk.py --out live/risk_today.json   # write somewhere else (the daily workflow does)

Uses the gradient-boosting model, refitted on all labelled history with the same tuning as the
study, and the k chosen in validation (results/chosen_policy.json). The gateway reads the file
on every request; it ignores forecasts older than INDENTURE_RISK_MAX_AGE_DAYS (default 5).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from research import data, features, models, policy  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "var" / "risk_today.json"))
    a = ap.parse_args(argv)
    if not a.offline:
        subprocess.run([sys.executable, str(ROOT / "scripts" / "fetch_data.py"), "--to-today"], check=True)
    d = data.load()
    X = features.build(d)
    gbm, params = models.final_gbm(X)
    today = X.index[-1]
    fc = float(np.exp(gbm.predict(X.loc[[today], features.FEATURES].to_numpy()))[0])
    k = json.loads((ROOT / "results" / "chosen_policy.json").read_text())["k"]
    tau = float(policy.tau(X["rv_22"], k).iloc[-1])
    m = min(1.0, tau / fc)
    row = X.loc[today]
    drivers = [f"VIX {np.exp(row['log_vix']):.1f}", f"5-day realized vol {np.exp(row['log_rv_5']):.0%}",
               f"22-day realized vol {np.exp(row['log_rv_22']):.0%}", f"S&P 500 drawdown {row['drawdown_252']:.1%}"]
    out = {"as_of": f"{today:%Y-%m-%d}", "model": "gradient boosting", "forecast_vol": round(fc, 4),
           "target_vol": round(tau, 4), "multiplier": round(m, 4), "horizon_days": features.H, "drivers": drivers}
    dest = Path(a.out)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
