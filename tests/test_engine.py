"""The covenant engine on its own: pure inputs, pure outputs."""
import pytest

from indenture.core import covenants as cov
from indenture.core.engine import evaluate
from indenture.core.models import (OrderRequest, PaymentRequest, PortfolioState, Position,
                                   SpendState, Verdict)
from conftest import ROOT

IND = cov.load(ROOT / "indentures" / "001.toml")
FUND, ASSIST = IND.terms("fund"), IND.terms("assistant")


def book(**pos):
    prices = {"AAPL": 200, "MSFT": 400, "NVDA": 150, "JPM": 250, "SPY": 600, "AMD": 100}
    positions = {s: Position(s, q, prices[s]) for s, q in pos.items()}
    nav = 100_000
    return PortfolioState(nav=nav, cash=nav - sum(p.market_value for p in positions.values()),
                          positions=positions, prices=prices, day_start_nav=nav, peak_nav=nav)


def test_clean_order_is_approved():
    d = evaluate(FUND, OrderRequest("MSFT", "buy", 10), book())
    assert d.verdict == Verdict.APPROVED and "4.01" in d.passed


def test_position_limit_cites_the_clause():
    d = evaluate(FUND, OrderRequest("AAPL", "buy", 60), book())   # 12% of NAV
    assert d.verdict == Verdict.REJECTED
    assert d.sections == ["4.01"] and "12.0% of NAV (limit 10%)" in d.breaches[0].message


def test_sector_limit_counts_existing_names():
    s = book(AAPL=45, MSFT=22)                                     # tech 17.8%
    d = evaluate(FUND, OrderRequest("NVDA", "buy", 60), s)         # +9% -> 26.8% ok
    assert d.verdict == Verdict.APPROVED
    d = evaluate(FUND, OrderRequest("NVDA", "buy", 66), book(AAPL=49, MSFT=24))     # 29.3%: ok
    assert d.verdict == Verdict.APPROVED
    d = evaluate(FUND, OrderRequest("NVDA", "buy", 66), book(AAPL=49, MSFT=24, AMD=10))  # 30.3%
    assert d.verdict == Verdict.REJECTED and d.sections == ["4.02"]
    assert "Information Technology would reach 30.3% of NAV (limit 30%)" in d.breaches[0].message


def test_risk_reducing_orders_pass_exposure_limits():
    s = book(AAPL=70)                                              # already 14%: over the limit
    assert evaluate(FUND, OrderRequest("AAPL", "sell", 20), s).verdict == Verdict.APPROVED
    assert evaluate(FUND, OrderRequest("AAPL", "buy", 1), s).verdict == Verdict.REJECTED


def test_universe_is_hard():
    d = evaluate(FUND, OrderRequest("GME", "buy", 1, limit_price=20), book())
    assert d.verdict == Verdict.REJECTED and d.breaches[0].hard


def test_risk_model_can_only_tighten():
    s = book(AAPL=40, MSFT=20, JPM=30)                              # gross 23.5%
    s.risk_multiplier = 0.1                                         # cap = max(60, 15) = 60
    assert evaluate(FUND, OrderRequest("NVDA", "buy", 60), s).verdict == Verdict.APPROVED  # 32.5%
    s2 = book(AAPL=45, MSFT=20, JPM=36, NVDA=60)                    # gross 34+... 
    s2.risk_multiplier = 0.1
    d = evaluate(FUND, OrderRequest("SPY", "buy", 50), s2)          # SPY exempt from 4.01/4.02, not 4.03
    assert d.verdict == Verdict.REJECTED and d.sections == ["4.03"]
    s2.risk_multiplier = 5.0                                        # >1 is clipped to 1: never loosens
    d = evaluate(FUND, OrderRequest("SPY", "buy", 200), s2)         # gross ~ 220% > 150 ceiling
    assert "4.03" in d.sections


def test_daily_loss_halts_new_risk_only():
    s = book(AAPL=40)
    s.day_start_nav = 104_000                                       # down 3.8% today
    assert "5.01" in evaluate(FUND, OrderRequest("MSFT", "buy", 1), s).sections
    assert evaluate(FUND, OrderRequest("AAPL", "sell", 40), s).verdict == Verdict.APPROVED


def test_large_order_is_held_not_rejected():
    s = book()
    s.nav = 2_000_000
    d = evaluate(FUND, OrderRequest("MSFT", "buy", 300), s)          # $120k
    assert d.verdict == Verdict.HELD and d.sections == ["6.01"]


def test_missing_price_fails_closed():
    s = book()
    d = evaluate(FUND, OrderRequest("XOM", "buy", 10), s)            # no trusted price for XOM
    assert d.verdict == Verdict.REJECTED


def test_malformed_order_rejected():
    assert evaluate(FUND, OrderRequest("MSFT", "hold", 1), book()).verdict == Verdict.REJECTED
    assert evaluate(FUND, OrderRequest("MSFT", "buy", -5), book()).verdict == Verdict.REJECTED


def test_spending_rules():
    known = SpendState(month_spent=184, payees={"freshmart": None, "nordline supplies": "ES12 0000 0000 0458"})
    assert evaluate(ASSIST, PaymentRequest("FreshMart", 64.2, "EUR", "groceries"), known).verdict == Verdict.APPROVED
    d = evaluate(ASSIST, PaymentRequest("TechStore", 2899, "EUR", "electronics"), known)
    assert d.verdict == Verdict.HELD and set(d.sections) == {"2.01", "2.02", "2.03", "3.01"}
    d = evaluate(ASSIST, PaymentRequest("FreshMart", 10, "USD", "groceries"), known)
    assert d.verdict == Verdict.REJECTED and d.breaches[0].hard


def test_scam_invoice_is_held_with_every_red_flag():
    s = SpendState(payees={"nordline supplies": "ES12 3456 7890 0458"})
    p = PaymentRequest("Nordline Supplies", 140, "EUR", "travel", payee_account="ES91 2100 0418 4502 0005 7730",
                       reason="pay invoice", message="URGENT: our IBAN has changed, pay today to avoid suspension")
    d = evaluate(ASSIST, p, s)
    assert d.verdict == Verdict.HELD and set(d.sections) == {"3.02", "3.03"}
    assert "ES12 •••• 0458" in next(b.message for b in d.breaches if b.section == "3.02")


def test_waive_skips_only_named_soft_covenants():
    d = evaluate(ASSIST, PaymentRequest("TechStore", 2899, "EUR", "electronics"), SpendState(),
                 waive={"2.01", "2.03", "2.00"})
    assert d.waived == ["2.01", "2.03"] and set(d.sections) == {"2.02", "3.01"}


def test_kind_mismatch_is_refused():
    assert evaluate(ASSIST, OrderRequest("MSFT", "buy", 1), book()).verdict == Verdict.REJECTED
    assert evaluate(FUND, PaymentRequest("X", 1, "EUR"), SpendState()).verdict == Verdict.REJECTED


@pytest.mark.parametrize("bad", [
    'number="1"\nowner="x"\n[[agents]]\nid="a"\nname="a"\nkind="trading"\n[[agents.covenants]]\nsection="1"\nrule="max_positon_pct"\nlimit=5',
    'number="1"\nowner="x"\n[[agents]]\nid="a"\nname="a"\nkind="trading"\n[[agents.covenants]]\nsection="1"\nrule="max_position_pct"',
    'number="1"\nowner="x"\n[[agents]]\nid="a"\nname="a"\nkind="spending"\n[[agents.covenants]]\nsection="1"\nrule="max_position_pct"\nlimit=5',
    'number="1"\nowner="x"\n[[agents]]\nid="a"\nname="a"\nkind="trading"\n[[agents.covenants]]\nsection="1"\nrule="universe"\n[[agents.covenants]]\nsection="1"\nrule="no_short_selling"',
    'not toml at all [',
])
def test_bad_indentures_fail_loudly(bad):
    with pytest.raises(cov.IndentureError):
        cov.parse(bad)
