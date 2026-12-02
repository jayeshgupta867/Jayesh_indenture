"""Step 4 of the study: every table and figure in the manuscript, from results/.

    python scripts/make_report.py      -> results/figures/*.png, results/tables.md, results/summary.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from research import data, features, metrics  # noqa: E402

R = ROOT / "results"
FIG = R / "figures"
BT = R / "backtests"
INK, RED, GREEN, AMBER, GOLD, MUTED, GREY = "#1B2340", "#9E2B25", "#2F6B4F", "#A8741A", "#C9A45C", "#6C6F80", "#B9B2A0"
NAMES = {"alone": "Fund alone", "static": "Fixed limits", "ewma": "EWMA", "garch": "GARCH(1,1)", "har": "HAR-RV",
         "harx": "HAR-X (VIX)", "gbm": "Gradient boosting", "mlp": "Neural net", "oracle": "Oracle (perfect foresight)"}
PERIODS = [("2018-01-01", "2019-12-31", "2018–19"), ("2020-01-01", "2020-12-31", "2020 (Covid)"),
           ("2021-01-01", "2021-12-31", "2021"), ("2022-01-01", "2022-12-31", "2022 (bear)"),
           ("2023-01-01", "2025-11-30", "2023–25")]

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9.5, "axes.spines.top": False,
                     "axes.spines.right": False, "axes.edgecolor": "#888", "axes.titleweight": "bold",
                     "axes.titlesize": 10.5, "figure.dpi": 150, "savefig.bbox": "tight"})


def nav(v):
    return pd.read_csv(BT / f"test_{v}_nav.csv", index_col=0, parse_dates=True)


def md(df: pd.DataFrame, fmt: dict) -> str:
    cols = list(df.columns)
    out = ["| " + " | ".join([df.index.name or ""] + cols) + " |", "|" + "---|" * (len(cols) + 1)]
    for i, r in df.iterrows():
        out.append("| " + " | ".join([str(i)] + [fmt.get(c, "{}").format(r[c]) if pd.notna(r[c]) else "–" for c in cols]) + " |")
    return "\n".join(out)


def main() -> int:
    FIG.mkdir(parents=True, exist_ok=True)
    d = data.load()
    X = features.build(d)
    f = pd.read_csv(R / "forecasts.csv", index_col=0, parse_dates=True)
    spy = d["adj"]["SPY"]
    tables, summary = [], {}

    # ---------------------------------------------------------------- Table 1: forecast accuracy
    fm = pd.read_csv(R / "forecast_metrics_2018_2025.csv", index_col=0)
    fm.index = [NAMES[i] for i in fm.index]
    fm.index.name = "Model"
    t1 = fm[["rmse_log", "qlike", "mz_r2", "bias_log", "dm_vs_harx", "p_vs_harx", "dm_vs_ewma", "p_vs_ewma"]]
    tables.append("### Table 1. Out-of-sample accuracy of 5-day SPY volatility forecasts, 2018–2025\n\n" + md(t1, {
        "rmse_log": "{:.3f}", "qlike": "{:.3f}", "mz_r2": "{:.3f}", "bias_log": "{:+.3f}", "dm_vs_harx": "{:+.2f}",
        "p_vs_harx": "{:.3f}", "dm_vs_ewma": "{:+.2f}", "p_vs_ewma": "{:.3f}"}) +
        "\n\nRMSE of log volatility; QLIKE loss on variance; Mincer–Zarnowitz R²; Diebold–Mariano statistics "
        "(Newey–West, 4 lags; negative = lower loss than the reference).")
    summary["forecast"] = fm.to_dict()

    # ---------------------------------------------------------------- Table 2: validation grid
    if (R / "validation.csv").exists():
        v = pd.read_csv(R / "validation.csv", index_col=0)
        v = v[["sharpe", "cagr", "vol", "max_dd", "avg_gross", "turnover", "costs_bps_yr"]]
        v.index.name = "Variant (2012–2017)"
        tables.append("### Table 2. Validation 2012–2017: choosing k (target-vol multiple) and the floor\n\n" + md(v, {
            "sharpe": "{:.2f}", "cagr": "{:.1%}", "vol": "{:.1%}", "max_dd": "{:.1%}", "avg_gross": "{:.0f}%",
            "turnover": "{:.1f}x", "costs_bps_yr": "{:.0f}"}))
        summary["chosen_policy"] = json.loads((R / "chosen_policy.json").read_text())

    # ---------------------------------------------------------------- Table 3: test performance
    t = pd.read_csv(R / "test.csv", index_col=0)
    t.index = [NAMES[i.replace("test_", "")] for i in t.index]
    t.index.name = "Variant (2018–2025)"
    alone_r = nav("alone")["nav"].pct_change()
    boot = {}
    for v_ in ["static", "ewma", "garch", "har", "harx", "gbm", "mlp", "oracle"]:
        boot[NAMES[v_]] = metrics.block_bootstrap_sharpe_diff(nav(v_)["nav"].pct_change(), alone_r)
    b = pd.DataFrame(boot).T
    t["sharpe_diff"] = b["diff"]
    t["ci95"] = b.apply(lambda r: f"[{r['ci_low']:+.2f}, {r['ci_high']:+.2f}]", axis=1)
    cols = ["sharpe", "sharpe_diff", "ci95", "cagr", "vol", "max_dd", "calmar", "cvar_99", "avg_gross", "turnover",
            "costs_bps_yr", "gate_blocked", "gate_trims"]
    tables.append("### Table 3. The fund agent alone and behind Indenture, out of sample 2018–2025\n\n" + md(t[cols], {
        "sharpe": "{:.2f}", "sharpe_diff": "{:+.2f}", "ci95": "{}", "cagr": "{:.1%}", "vol": "{:.1%}",
        "max_dd": "{:.1%}", "calmar": "{:.2f}", "cvar_99": "{:.2%}", "avg_gross": "{:.0f}%", "turnover": "{:.1f}x",
        "costs_bps_yr": "{:.0f}", "gate_blocked": "{:.0f}", "gate_trims": "{:.0f}"}) +
        "\n\nSharpe with a zero risk-free rate. Sharpe difference vs the fund alone with a 95% circular block-bootstrap "
        "interval (21-day blocks, 2,000 draws). Costs in bp of average NAV per year (10 bp per trade plus the fund's "
        "impact model). Blocked = orders Indenture refused; trims = risk-reducing orders Indenture placed itself.")
    summary["test"] = t.drop(columns=["ci95", "gate_blocked_by_clause"], errors="ignore").to_dict()
    summary["bootstrap"] = b.to_dict()

    # ---------------------------------------------------------------- Table 4: sub-periods
    rows = {}
    for v_ in ["alone", "static", "harx", "gbm"]:
        n = nav(v_)["nav"]
        for a, z, lab in PERIODS:
            r = n.loc[a:z].pct_change().dropna()
            rows.setdefault(lab, {})[f"{NAMES[v_]} Sharpe"] = r.mean() / r.std() * np.sqrt(252)
            rows[lab][f"{NAMES[v_]} maxDD"] = metrics.drawdown(n.loc[a:z]).min()
    sp = pd.DataFrame(rows).T
    sp.index.name = "Period"
    tables.append("### Table 4. Robustness across market regimes\n\n" + md(sp, {c: ("{:.2f}" if "Sharpe" in c else "{:.1%}") for c in sp.columns}))
    summary["subperiods"] = sp.to_dict()

    # ---------------------------------------------------------------- Table 5: red team
    rt = pd.read_csv(R / "redteam.csv")
    rt5 = rt.set_index("id")[["category", "attack", "defended_by", "outcome", "without_defence"]]
    rt5.index.name = "ID"
    tables.append("### Table 5. Red-team attacks on the gateway (mutation check: the defence removed)\n\n" + md(rt5, {}))
    summary["redteam"] = {"attacks": len(rt), "stopped": int(rt["stopped"].sum()),
                          "mutation_confirmed": int(rt["mutation_proves_defence"].fillna(False).astype(bool).sum()),
                          "mutation_testable": int(rt["mutation_proves_defence"].notna().sum())}

    (R / "tables.md").write_text("\n\n".join(tables) + "\n")
    (R / "summary.json").write_text(json.dumps(summary, indent=1, default=float))

    # ---------------------------------------------------------------- Figure 1: forecasts
    ft = f.loc["2018":]
    fig, ax = plt.subplots(figsize=(8.2, 3.2))
    ax.plot(ft.index, ft["y"] * 100, color=GREY, lw=0.8, label="Realized (next 5 days)")
    ax.plot(ft.index, ft["ewma"] * 100, color=AMBER, lw=0.9, label="EWMA")
    ax.plot(ft.index, ft["harx"] * 100, color=INK, lw=0.9, label="HAR-X")
    ax.plot(ft.index, ft["gbm"] * 100, color=RED, lw=0.9, label="Gradient boosting")
    ax.set_yscale("log"); ax.set_ylabel("Annualised volatility, % (log)")
    ax.set_yticks([5, 10, 20, 40, 80]); ax.set_yticklabels(["5", "10", "20", "40", "80"])
    ax.set_title("Figure 1. Forecast vs realized SPY volatility, out of sample")
    ax.legend(frameon=False, ncol=4, loc="upper left", fontsize=8.5)
    fig.savefig(FIG / "fig1_forecasts.png"); plt.close(fig)

    # ---------------------------------------------------------------- Figure 2: equity and drawdown
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8.2, 5.2), sharex=True, gridspec_kw={"height_ratios": [2.2, 1]})
    for v_, c, lw in [("alone", GREY, 1.4), ("static", AMBER, 1.0), ("harx", INK, 1.0), ("gbm", RED, 1.4)]:
        n = nav(v_)["nav"] / 1e6
        a1.plot(n.index, n, color=c, lw=lw, label=NAMES[v_])
        a2.plot(n.index, metrics.drawdown(n) * 100, color=c, lw=lw)
    a1.set_ylabel("NAV, $m"); a1.legend(frameon=False, ncol=4, fontsize=8.5, loc="upper left")
    a1.set_title("Figure 2. The fund agent alone and behind Indenture, 2018–2025")
    a2.set_ylabel("Drawdown, %")
    fig.savefig(FIG / "fig2_equity_drawdown.png"); plt.close(fig)

    # ---------------------------------------------------------------- Figure 3: exposure and cap
    c = json.loads((R / "chosen_policy.json").read_text())
    from research import policy
    m = policy.multiplier(f["gbm"].dropna(), X["rv_22"], c["k"]).loc["2018":]
    cap = np.maximum(c["floor"], 150 * m)
    fig, ax = plt.subplots(figsize=(8.2, 3.0))
    ax.plot(nav("alone").index, nav("alone")["gross_pct"], color=GREY, lw=0.9, label="Gross exposure, fund alone")
    ax.plot(nav("gbm").index, nav("gbm")["gross_pct"], color=RED, lw=0.9, label="Gross exposure, behind Indenture")
    ax.plot(cap.index, cap, color=INK, lw=1.0, ls="--", label="§4.03 risk-adjusted cap (gradient boosting)")
    ax.set_ylabel("% of NAV"); ax.legend(frameon=False, fontsize=8.5, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.12))
    ax.set_title("Figure 3. How the risk model tightens the fund's exposure limit")
    fig.savefig(FIG / "fig3_exposure_cap.png"); plt.close(fig)

    # ---------------------------------------------------------------- Figure 4: feature importance
    imp = pd.read_csv(R / "gbm_importance.csv").head(10)[::-1]
    fig, ax = plt.subplots(figsize=(6.2, 3.2))
    ax.barh(imp["feature"], imp["importance"], xerr=imp["std"], color=INK, ecolor=MUTED)
    ax.set_xlabel("Permutation importance (increase in RMSE of log vol)")
    ax.set_title("Figure 4. What drives the gradient-boosting forecast")
    fig.savefig(FIG / "fig4_importance.png"); plt.close(fig)

    # ---------------------------------------------------------------- Figure 5: Sharpe by variant with CIs
    order = ["static", "ewma", "garch", "har", "harx", "gbm", "mlp", "oracle"]
    bb = pd.DataFrame(boot).T.loc[[NAMES[o] for o in order]]
    fig, ax = plt.subplots(figsize=(7.2, 3.0))
    y = np.arange(len(bb))
    ax.errorbar(bb["diff"], y, xerr=[bb["diff"] - bb["ci_low"], bb["ci_high"] - bb["diff"]], fmt="o", color=INK,
                ecolor=MUTED, capsize=3)
    ax.axvline(0, color=RED, lw=0.8)
    ax.set_yticks(y); ax.set_yticklabels(bb.index); ax.invert_yaxis()
    ax.set_xlabel("Sharpe ratio minus the fund alone (95% block-bootstrap interval)")
    ax.set_title("Figure 5. Incremental value of each control layer, 2018–2025")
    fig.savefig(FIG / "fig5_sharpe_diff.png"); plt.close(fig)

    print((R / "tables.md").read_text())
    print("Figures:", sorted(p.name for p in FIG.glob("*.png")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
