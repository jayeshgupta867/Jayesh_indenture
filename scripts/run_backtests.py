"""Step 2 of the study: the fund agent alone vs behind Indenture, 2012-2025.

    python scripts/run_backtests.py validate    # 2012-2017: choose k and floor (GBM signal)
    python scripts/run_backtests.py test        # 2018-2025: every variant with the chosen settings
    python scripts/run_backtests.py all

Needs results/forecasts.csv (scripts/run_forecasts.py) and the fund repo (FUND_REPO).
Runs two variants at a time; about 6 minutes per variant on a laptop.
"""
from __future__ import annotations

import json
import sys
import time
from multiprocessing import Pool
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from research import backtest, data, features, metrics, policy  # noqa: E402

OUT = ROOT / "results"
BT = OUT / "backtests"
VAL = ("2012-01-03", "2017-12-29")
TEST = ("2018-01-02", "2025-11-28")
CEILING = 150.0                     # the fund mandate's own gross limit
GRID = [{"k": k, "floor": fl} for k in (1.0, 1.25, 1.5) for fl in (25.0, 50.0)]
MODELS = ["ewma", "garch", "har", "harx", "gbm", "mlp"]


def _inputs():
    d = data.load()
    X = features.build(d)
    f = pd.read_csv(OUT / "forecasts.csv", index_col=0, parse_dates=True)
    return d, X, f


def _job(args):
    try:
        return _job_inner(args)
    except Exception as e:  # noqa: BLE001  (report, do not crash the pool)
        import traceback
        print(f"  {args[0]} FAILED: {type(e).__name__}: {e}\n{traceback.format_exc()}", flush=True)
        return {"variant": args[0], "error": f"{type(e).__name__}: {e}"}


def _job_inner(args):
    name, start, end, cfg = args
    d, X, f = _inputs()
    gate = None
    if cfg is not None:
        if cfg["signal"] == "static":
            m = None
        else:
            fc = X["y"].reindex(f.index) if cfg["signal"] == "oracle" else f[cfg["signal"]]
            m = policy.multiplier(fc.dropna(), X["rv_22"], cfg["k"])
        gate = {"ceiling": CEILING, "floor": cfg["floor"], "multiplier": m}
    t = time.time()
    res = backtest.run(d, start, end, gate)
    res["nav"].to_csv(BT / f"{name}_nav.csv", float_format="%.4f")
    res["trades"].to_csv(BT / f"{name}_trades.csv", index=False, float_format="%.4f")
    p = metrics.perf(res["nav"], res["trades"], d["adj"]["SPY"])
    g = res.get("gate")
    if g:
        pd.DataFrame(g.pop("blocked_log")).to_csv(BT / f"{name}_blocked.csv", index=False)
        p |= {f"gate_{k}": v for k, v in g.items() if k != "blocked_by_clause"}
        p["gate_blocked_by_clause"] = json.dumps(g["blocked_by_clause"])
    p |= {"variant": name, "start": start, "end": end, "minutes": round((time.time() - t) / 60, 1)}
    print(f"  {name:<28} Sharpe {p['sharpe']:.2f}  CAGR {p['cagr']:.1%}  maxDD {p['max_dd']:.1%}  ({p['minutes']} min)", flush=True)
    return p


def validate():
    jobs = [("val_alone", *VAL, None)] + [(f"val_gbm_k{c['k']}_f{c['floor']:g}", *VAL, {"signal": "gbm", **c}) for c in GRID]
    with Pool(2) as pool:
        rows = pool.map(_job, jobs, chunksize=1)
    df = pd.DataFrame(rows).set_index("variant")
    df.to_csv(OUT / "validation.csv", float_format="%.5f")
    best = df.drop(index="val_alone").sort_values("sharpe", ascending=False).iloc[0]
    choice = {"k": float(best.name.split("_k")[1].split("_f")[0]), "floor": float(best.name.split("_f")[1]),
              "selected_by": "highest Sharpe on 2012-2017 (validation)", "variant": best.name}
    (OUT / "chosen_policy.json").write_text(json.dumps(choice, indent=2))
    print("Chosen:", choice)
    return choice


def test():
    c = json.loads((OUT / "chosen_policy.json").read_text())
    jobs = [("test_alone", *TEST, None), ("test_static", *TEST, {"signal": "static", "k": c["k"], "floor": c["floor"]})]
    jobs += [(f"test_{m}", *TEST, {"signal": m, "k": c["k"], "floor": c["floor"]}) for m in MODELS + ["oracle"]]
    with Pool(2) as pool:
        rows = pool.map(_job, jobs, chunksize=1)
    pd.DataFrame(rows).set_index("variant").to_csv(OUT / "test.csv", float_format="%.5f")


if __name__ == "__main__":
    backtest.fund_repo()          # so the parent process can unpickle anything the fund raises
    BT.mkdir(parents=True, exist_ok=True)
    stage = sys.argv[1] if len(sys.argv) > 1 else "all"
    t0 = time.time()
    if stage in ("validate", "all"):
        print("Validation 2012-2017:"); validate()
    if stage in ("test", "all"):
        print("Test 2018-2025:"); test()
    print(f"Done in {(time.time() - t0) / 60:.0f} min")
