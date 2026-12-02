"""The risk feed: today's forecast from the research model, read by the gateway.

`python -m research.forecast today` writes var/risk_today.json:
    {"as_of": "2025-11-28", "model": "gbm", "forecast_vol": 0.18, "target_vol": 0.15,
     "multiplier": 0.83, "drivers": [...], "note": "..."}
The multiplier scales covenant ceilings that use rule = "risk_scaled_gross". It is clipped to
(0, 1], so the model can only tighten the Owner's limits. Missing or stale file: multiplier 1
(fixed limits), and the dashboard says so.
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

MAX_AGE_DAYS = int(os.environ.get("INDENTURE_RISK_MAX_AGE_DAYS", 5))


class RiskFeed:
    def __init__(self, path: str | Path, today=date.today):
        self.path, self.today = Path(path), today

    def __call__(self) -> dict:
        return self.read()

    def read(self) -> dict:
        if not self.path.exists():
            return {"multiplier": 1.0, "note": "", "status": "no forecast yet: fixed limits apply"}
        try:
            r = json.loads(self.path.read_text())
            as_of = datetime.strptime(r["as_of"], "%Y-%m-%d").date()
            m = min(1.0, max(0.01, float(r["multiplier"])))
        except (ValueError, KeyError, TypeError):
            return {"multiplier": 1.0, "note": "", "status": "forecast file unreadable: fixed limits apply"}
        age = (self.today() - as_of).days
        if age > MAX_AGE_DAYS:
            # A stale forecast cannot loosen anything, but it should not keep limits tight forever either:
            # fall back to the Owner's fixed ceilings and say so.
            return r | {"multiplier": 1.0, "note": "", "status": f"forecast is {age} days old: fixed limits apply"}
        note = f"{r.get('model', 'model')} forecasts {r['forecast_vol']:.0%} volatility vs {r['target_vol']:.0%} target"
        return r | {"multiplier": m, "note": note, "status": "active"}
