# Indenture

**Scoped, revocable authority for AI agents: what they can spend, trade and pay.**

**Live demo: [indenture-j0un.onrender.com](https://indenture-j0un.onrender.com)**: click *Enter the live demo*
(the money is simulated, and since it runs on the free plan the first visit after a quiet spell takes about a minute to wake up).

## Why I built this

AI agents today are no longer just answering questions, they shop online, pay invoices and even
manage portfolios on their own. While building my paper hedge fund for a previous course, I kept
asking myself one question: what happens if the agent gets it wrong? Whoever holds the card number
or the broker keys can move the money, and an agent can be wrong, buggy or even tricked by a prompt
hidden inside an email, which is something it would never notice by itself. In my opinion it is
utmost important that there is something standing between the agent and the money, and that
"something" is what I have tried to build with Indenture, as my capstone for the AI for Finance
course at IE University.

The name comes from finance itself. An indenture is the legal document that binds a bond issuer
to its bondholders through a list of covenants, rules the issuer has agreed to follow and cannot
simply ignore when it is convenient. I believe an AI agent should be bound in the same way. I had
first thought of calling it "Covenant", but that name was already being used by similar projects,
so Indenture it was.

## What it does

Indenture sits between the agents and the money:

- Agents get a token that can only **request**. Indenture itself holds the card and the broker
  keys, so an agent can never go around it.
- Every request is checked against the **indenture**, a readable document of numbered covenants
  (for example "§4.02 Sector: max 30% of NAV"). Each refusal cites the exact clause it broke, so
  both the agent and the Owner know why it was refused.
- Whatever needs a human waits for the **Owner**, who can approve, decline, grant a **one-time
  override** (executed by Indenture itself and never reusable by the agent) or let a shopping
  assistant **retry one purchase**.
- A **risk model** forecasts market volatility every day and can only **tighten** the trading
  agent's exposure limit when markets get turbulent, never loosen it.
- **Payment methods**: the Owner chooses which cards or PayPal account each spending agent is
  allowed to use (only the last four digits are stored, never a full card number), sets a default
  and an optional limit for each method. A method the Owner did not allow is rejected straight
  away. In this project every method is simulated; in production a card issuer's or PayPal's
  token would sit behind each one.
- A **kill switch** freezes every agent at once, and a **hash-chained ledger** records every
  request, decision and Owner action, so that nobody can quietly change the trail afterwards.

![Dashboard](docs/screenshots/dashboard.png)

## Quick start (local, no accounts needed)

```bash
pip install -r requirements.txt
python -m indenture init --email you@example.com --name "Your Name"
python -m indenture demo          # optional: replay the demo scenario into the database
python -m indenture serve         # open http://localhost:8000
```

Sign in with your email: if no email server is configured, the one-time sign-in link shows up on
the page and in the terminal. After that, add a passkey under **Security** (Touch ID or your
phone). From then on, sealing the indenture, overrides, unfreezing and issuing agent tokens will
all ask for it.

By default the trading agent uses a **simulated broker** priced at the last real close in
`data/`. To use Alpaca paper trading instead, set `BROKER=alpaca` with `ALPACA_KEY_ID` and
`ALPACA_SECRET_KEY` (live trading needs `ALPACA_LIVE=1` to be set explicitly, I did not want it
to ever switch on by accident). All the settings are in `indenture/config.py`.

## Hosted demo

The demo is running at **https://indenture-j0un.onrender.com**. If you would like to host your own copy:

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/jayeshgupta867/Jayesh_indenture)

`render.yaml` runs the app on Render's free plan in **public demo mode** (`INDENTURE_PUBLIC_DEMO=1`).
On start it seals the indenture, replays the demo scenario, and the sign-in page offers
**Enter the live demo**, a shared sandbox with simulated money (passkeys are turned off on that
shared account). Free services go to sleep after 15 idle minutes, wake up on the next visit and
reseed themselves. A weekday workflow (`.github/workflows/risk.yml`) refreshes the market data
after the US close, runs the gradient-boosting volatility model and commits
`live/risk_today.json`. The demo reads this file, so its §4.03 exposure cap follows the real market.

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

Tokens are issued for each agent on the **Agents** page (or `python -m indenture init` writes
them to `var/agent_tokens.env`). The full API can be found at `/docs` in the running app.

### The fund agent

Indenture governs my paper hedge fund,
[Jayesh_hedge-fund-agent-eval](https://github.com/jayeshgupta867/Jayesh_hedge-fund-agent-eval),
without changing a single line of it. `integrations/fund_gate.py` wraps the three ledger methods
through which the fund books every trade, so every trade has to become a request to Indenture first.

```bash
git clone https://github.com/jayeshgupta867/Jayesh_hedge-fund-agent-eval ../Jayesh_hedge-fund-agent-eval
python -m integrations.run_fund               # today's step, after the US close (Yahoo data)
python -m integrations.run_fund --replay 20   # the last 20 cached days, offline
BROKER=fund python -m indenture serve         # the dashboard shows the fund's book
```

## The indenture

`indentures/001.toml` is the document both agents are bound by. An excerpt:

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

Any covenant can be made `hard = true` (no override can waive it) and can `exempt` some symbols
(for example the index hedge). An unknown rule, a missing parameter or a duplicated section
number is refused at the time of sealing and nothing changes, so a simple typo can never switch a
limit off.

## Design principles

These are the five principles I followed while building it:

1. **Authority sits outside the agent.** Agents never hold credentials; their tokens can only request.
2. **Checks can only stop, hold or shrink.** No covenant can create or enlarge a trade, and the
   risk model's multiplier is clipped to (0, 1].
3. **Trusted state only.** Exposure is measured at Indenture's own price and book, never at a
   price or position the agent reports. If there is no trusted price, the order is rejected.
4. **Humans keep the final authority, but only once.** Overrides and retry permits are single-use,
   bound to the exact order or payee and amount, and they expire.
5. **Everything is evidence.** Every decision is stored in the hash-chained ledger (`/ledger`,
   where it can be verified and exported).

## Reproducing the study

The research question of my capstone study is whether a learned, risk-adaptive control layer
adds economic value to an autonomous trading agent, when compared to the agent alone and to fixed
limits. Every number, table and figure in the manuscript comes from the steps below (with fixed
seeds, it takes about 1.5 hours on a laptop):

```bash
python scripts/fetch_data.py       # once: Yahoo prices 2009–2025 for the fund's 104 stocks, SPY and VIX (already in data/)
python scripts/run_forecasts.py    # walk-forward volatility forecasts: EWMA, GARCH, HAR, HAR-X, gradient boosting, neural net
python scripts/run_backtests.py    # validation 2012–2017 (choose settings), test 2018–2025 (all variants)
python scripts/run_redteam.py      # 20 attacks on the gateway, with mutation checks
python scripts/make_report.py      # results/tables.md and results/figures/
python -m pytest -q                # the test suite
```

`data/meta.json` records the download date, the source and a SHA-256 checksum of every data file
(`research.data.verify_checksums()`). The backtest imports the fund repository unchanged from
`FUND_REPO` (by default a sibling folder); the study used fund commit `4933e41`.

### Results (out of sample, 2018–2025)

| | Agent alone | Fixed limits | Behind Indenture (gradient boosting) |
|---|---|---|---|
| Sharpe ratio | 0.02 | 0.02 | −0.08 (Δ −0.10, 95% CI −0.37 to +0.17) |
| Volatility | 6.3% | 6.4% | 5.7% |
| Average gross exposure | 113% | 112% | 98% |
| 99% expected shortfall (daily) | −1.41% | −1.44% | −1.29% |
| Maximum drawdown | −21.6% | −21.6% | −20.1% |

- **Forecasts:** gradient boosting and HAR-X (with the VIX) turned out to be the most accurate of
  the six models (log RMSE 0.441 each), and both beat EWMA, GARCH and HAR-RV (Diebold–Mariano p < 0.001).
- **Economics:** the learned limit lowers the risk but not the risk-adjusted return, and none of
  the differences are significant. Surprisingly, even perfect volatility foresight lowers the
  Sharpe ratio, because this beta-hedged agent earns its best returns on the most turbulent days
  (Sharpe 0.90 in the top forecast-volatility quintile). What I learned from this is that a limit
  should be keyed to the agent's own risk and not just the market's.
- **Control:** 20 out of 20 red-team attacks were stopped, and each defence was confirmed by a
  mutation check (`results/redteam.csv`).

Every number above can be found in `results/` (`tables.md`, `test.csv`, `summary.json`, figures).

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

I would like to be honest about what this project does not do yet:

- **Survivorship bias.** The universe is made of today's large caps, so the 2012–2025 replays
  overstate what was actually knowable back then; however, this affects all the variants equally.
- **Simulated execution.** Orders fill at the close with 10 bp plus an impact estimate; there are
  no borrow costs, partial fills or intraday risk.
- **One market risk signal.** The model forecasts S&P 500 volatility, not the fund's own risk.
- **The scam rules are signals, not proof.** A careful scammer using a payee's real account
  would still pass §3.02, but the per-purchase and budget limits would still put a cap on the loss.
- **Not production security.** There is no external audit, only a single Owner and SQLite
  storage. It should be treated as a research prototype and not something to put real money behind, at least not yet.
