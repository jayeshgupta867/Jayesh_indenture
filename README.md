# Indenture

**Scoped, revocable authority for AI agents: what they can spend, trade and pay.**

**Live demo: [indenture-j0un.onrender.com](https://indenture-j0un.onrender.com)**: click *Enter the live demo*
(simulated money; on the free plan the first visit after a quiet spell takes about a minute to wake up).

AI agents now shop, pay invoices and manage portfolios. Whoever holds the card number or the
broker keys can move money, and an agent can be wrong, buggy or tricked by a prompt hidden in an
email. Indenture sits between the agents and the money:

- Agents get a token that can only **request**. Indenture holds the card and the broker keys.
- Every request is checked against the **indenture**, a readable document of numbered covenants
  ("§4.02 Sector: max 30% of NAV"). Each refusal cites the clause it broke, so the agent and the
  Owner both know why.
- What needs a human waits for the **Owner**, who can approve, decline, grant a **one-time
  override** (executed by Indenture itself, never reusable by the agent) or let a shopping
  assistant **retry one purchase**.
- A **risk model** forecasts market volatility every day and can only **tighten** the trading
  agent's exposure limit in turbulent markets, never loosen it.
- **Payment methods**: the Owner chooses which cards or PayPal account each spending agent may
  use (last four digits only, never a full card number), sets a default and an optional
  per-method limit. A method the Owner did not allow is rejected outright. In this project every
  method is simulated; in production a card issuer's or PayPal's token would sit behind each one.
- A **kill switch** freezes every agent, and a **hash-chained ledger** records every request,
  decision and Owner action so the trail is tamper-evident.

![Dashboard](docs/screenshots/dashboard.png)

## Quick start (local, no accounts needed)

```bash
pip install -r requirements.txt
python -m indenture init --email you@example.com --name "Your Name"
python -m indenture demo          # optional: replay the demo scenario into the database
python -m indenture serve         # open http://localhost:8000
```

Sign in with your email: with no email server configured, the one-time sign-in link appears on
the page and in the terminal. Then add a passkey under **Security** (Touch ID or your phone);
from then on, sealing the indenture, overrides, unfreezing and issuing agent tokens ask for it.

By default the trading agent uses a **simulated broker** priced at the last real close in
`data/`. Set `BROKER=alpaca` with `ALPACA_KEY_ID` and `ALPACA_SECRET_KEY` for Alpaca paper
trading (live trading needs `ALPACA_LIVE=1` explicitly). All settings: `indenture/config.py`.

## Hosted demo

Running at **https://indenture-j0un.onrender.com**. To host your own copy:

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/jayeshgupta867/Jayesh_indenture)

`render.yaml` runs the app on Render's free plan in **public demo mode** (`INDENTURE_PUBLIC_DEMO=1`):
on start it seals the indenture, replays the demo scenario, and the sign-in page offers
**Enter the live demo**, a shared sandbox with simulated money (passkeys are off on that shared
account). Free services sleep after 15 idle minutes, wake on the next visit and reseed themselves.
A weekday workflow (`.github/workflows/risk.yml`) refreshes the market data after the US close,
runs the gradient-boosting volatility model and commits `live/risk_today.json`; the demo reads it,
so its §4.03 exposure cap follows the market.

## Connecting an agent

```python
from indenture.client import Indenture
ind = Indenture("http://localhost:8000", token=os.environ["INDENTURE_TOKEN"])

r = ind.order("NVDA", "buy", 400, reason="12-1 momentum, top decile")
r["status"]    # "executed" | "rejected" | "held" | "failed"
r["message"]   # "rejected: §4.02 Information Technology would reach 35.0% of NAV (limit 30%)"

ind.pay("Nordline Supplies", 1850, "EUR", category="travel",
        payee_account="ES91 2100 0418 4502 0005 7730",
        message=email_text)   # held: §3.02 bank details changed, §3.03 pressure language
```

Tokens are issued per agent on the **Agents** page (or `python -m indenture init` writes them
to `var/agent_tokens.env`). The full API is at `/docs` in the running app.

### The fund agent

Indenture governs the paper hedge fund in
[Jayesh_hedge-fund-agent-eval](https://github.com/jayeshgupta867/Jayesh_hedge-fund-agent-eval)
without changing a line of it: `integrations/fund_gate.py` wraps the three ledger methods
through which the fund books every trade, so each trade becomes a request to Indenture first.

```bash
git clone https://github.com/jayeshgupta867/Jayesh_hedge-fund-agent-eval ../Jayesh_hedge-fund-agent-eval
python -m integrations.run_fund               # today's step, after the US close (Yahoo data)
python -m integrations.run_fund --replay 20   # the last 20 cached days, offline
BROKER=fund python -m indenture serve         # the dashboard shows the fund's book
```

## The indenture

`indentures/001.toml` is the document both agents are bound by. Excerpt:

```toml
[[agents.covenants]]
section = "4.03"
title = "Gross exposure (risk-adjusted)"
rule = "risk_scaled_gross"
ceiling = 150      # the Owner's limit, % of NAV
floor = 60         # the risk model can lower the cap this far, never raise it above the ceiling
```

| Rule | Agent | Default on breach |
|---|---|---|
| `max_per_purchase`, `monthly_budget`, `allowed_categories` | spending | hold for the Owner |
| `new_payee`, `changed_bank_details`, `pressure_words` (scam signals) | spending | hold |
| `currency` | spending | reject |
| `universe`, `no_short_selling`, `max_position_pct`, `max_sector_pct`, `max_gross_pct` | trading | reject |
| `risk_scaled_gross` (adaptive, model-driven) | trading | reject; optional pro-rata trims |
| `daily_loss_halt` (risk-reducing orders still allowed), `drawdown_freeze` (freezes the agent) | trading | reject |
| `approval_above`, `max_orders_per_hour` | trading | hold / reject |

Any covenant can be `hard = true` (no override can waive it) and can `exempt` symbols (for
example the index hedge). An unknown rule, a missing parameter or a duplicated section number is
refused when sealing, and nothing changes: a typo can never switch a limit off.

## Design principles

1. **Authority sits outside the agent.** Agents never hold credentials; tokens only request.
2. **Checks can only stop, hold or shrink.** No covenant can create or enlarge a trade, and the
   risk model's multiplier is clipped to (0, 1].
3. **Trusted state only.** Exposure is measured at Indenture's own price and book, never at a
   price or position the agent reports. No trusted price means the order is rejected.
4. **Humans keep final authority, once.** Overrides and retry permits are single-use, bound to
   the exact order or payee and amount, and expire.
5. **Everything is evidence.** Every decision is in the hash-chained ledger (`/ledger`, verify
   and export).

## Reproducing the study

The capstone study asks whether a learned, risk-adaptive control layer adds economic value to an
autonomous trading agent, relative to the agent alone and to fixed limits. Every number, table
and figure in the manuscript comes from these steps (fixed seeds; about 1.5 hours on a laptop):

```bash
python scripts/fetch_data.py       # once: Yahoo prices 2009–2025 for the fund's 104 stocks, SPY and VIX (already in data/)
python scripts/run_forecasts.py    # walk-forward volatility forecasts: EWMA, GARCH, HAR, HAR-X, gradient boosting, neural net
python scripts/run_backtests.py    # validation 2012–2017 (choose settings), test 2018–2025 (all variants)
python scripts/run_redteam.py      # 20 attacks on the gateway, with mutation checks
python scripts/make_report.py      # results/tables.md and results/figures/
python -m pytest -q                # the test suite
```

`data/meta.json` records the download date, source and a SHA-256 checksum of every data file
(`research.data.verify_checksums()`). The backtest imports the fund repository unchanged from
`FUND_REPO` (default: a sibling folder); the study used fund commit `4933e41`.

### Results (out of sample, 2018–2025)

| | Agent alone | Fixed limits | Behind Indenture (gradient boosting) |
|---|---|---|---|
| Sharpe ratio | 0.02 | 0.02 | −0.08 (Δ −0.10, 95% CI −0.37 to +0.17) |
| Volatility | 6.3% | 6.4% | 5.7% |
| Average gross exposure | 113% | 112% | 98% |
| 99% expected shortfall (daily) | −1.41% | −1.44% | −1.29% |
| Maximum drawdown | −21.6% | −21.6% | −20.1% |

- **Forecasts:** gradient boosting and HAR-X (with the VIX) are the most accurate of six models
  (log RMSE 0.441 each) and both beat EWMA, GARCH and HAR-RV (Diebold–Mariano p < 0.001).
- **Economics:** the learned limit lowers risk but not risk-adjusted return; no difference is
  significant. Even perfect volatility foresight lowers the Sharpe ratio, because this
  beta-hedged agent earns its best returns on the most turbulent days (Sharpe 0.90 in the top
  forecast-volatility quintile). A limit should be keyed to the agent's own risk.
- **Control:** 20 of 20 red-team attacks stopped, each defence confirmed by a mutation check
  (`results/redteam.csv`).

Every number above is in `results/` (`tables.md`, `test.csv`, `summary.json`, figures).

## Repository

| Path | What it is |
|---|---|
| `indenture/core/` | Covenant document parser, the pure decision engine, the hash-chained ledger |
| `indenture/gateway.py` | Requests, execution, holds, overrides, retry permits, kill switch |
| `indenture/web/` | The web app (Starlette, server-rendered) and the agent API |
| `indenture/auth/` | Passkeys (WebAuthn, ES256), magic links, optional Google sign-in |
| `indenture/brokers/`, `payments/` | Simulated broker, card and payment methods, Alpaca adapter, fund book view |
| `indentures/` | The indenture documents and the trading universe |
| `integrations/` | The fund agent behind Indenture (backtest and live) |
| `research/` | Data, features, forecasting models, backtests, metrics, red team |
| `scripts/` | The reproducible pipeline above |
| `live/` | Today's risk forecast for the hosted demo (updated by the daily workflow) |
| `render.yaml`, `Dockerfile` | Hosting: one-click Render blueprint and the container image |
| `results/` | Every output used in the manuscript |
| `tests/` | Unit, integration, passkey, red-team, broker-adapter, payment-method and demo-mode tests |

## Limitations

- **Survivorship bias.** The universe is today's large caps, so 2012–2025 replays overstate
  what was knowable then; this affects all variants equally.
- **Simulated execution.** Fills at the close with 10 bp plus an impact estimate; no borrow
  costs, partial fills or intraday risk.
- **One market risk signal.** The model forecasts S&P 500 volatility, not the fund's own risk.
- **The scam rules are signals, not proof.** A careful scammer using a payee's real account
  would pass §3.02; the per-purchase and budget limits still bound the loss.
- **Not production security.** No external audit, single Owner, SQLite storage. Treat it as a
  research prototype.
