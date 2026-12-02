"""The fund agent behind Indenture, on five real days (skipped if the fund repo or data are absent)."""
import os
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
FUND = Path(os.environ.get("FUND_REPO", ROOT.parent / "Jayesh_hedge-fund-agent-eval"))
pytestmark = pytest.mark.skipif(not (FUND / "fund" / "engine").exists() or not (ROOT / "data" / "adj_close.csv.gz").exists(),
                                reason="needs the fund repo (FUND_REPO) and data/ (scripts/fetch_data.py)")


def test_gate_blocks_risk_increases_above_the_cap_and_trims():
    from research import backtest, data
    d = data.load()
    alone = backtest.run(d, "2020-03-02", "2020-03-13")
    m = pd.Series(0.2, index=d["adj"].index)                       # a very cautious risk model
    gated = backtest.run(d, "2020-03-02", "2020-03-13", {"ceiling": 150, "floor": 25, "multiplier": m})
    g = gated["gate"]
    assert g["ledger_ok"] and g["requested"] >= g["executed"]
    assert gated["nav"]["gross_pct"].iloc[-1] <= 30 * 1.05 + 1e-6      # cap = max(25, 150 x 0.2) = 30, +5% band
    assert alone["nav"]["gross_pct"].iloc[-1] > gated["nav"]["gross_pct"].iloc[-1]
    assert set(g["blocked_by_clause"]) <= {"4.03", "5.01"}
