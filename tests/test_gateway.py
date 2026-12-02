"""End-to-end behaviour of the gateway: agents request, the Owner decides, the ledger records."""
import pytest

from indenture.core.models import OrderRequest, PaymentRequest
from indenture.gateway import GatewayError


def test_tokens_are_scoped_and_hashed(gw):
    assert gw.authenticate(gw.tokens["fund"]) == "fund"
    with pytest.raises(GatewayError):
        gw.authenticate("ind_fund_guess")
    raw = gw.conn.execute("SELECT token_hash FROM agents WHERE id='fund'").fetchone()[0]
    assert gw.tokens["fund"] not in raw


def test_approved_order_executes_at_trusted_price(gw):
    r = gw.request_order("fund", OrderRequest("MSFT", "buy", 10, reason="momentum"))
    assert r["status"] == "executed" and r["result"]["price"] == 400.0
    assert gw.broker.positions()["MSFT"].qty == 10


def test_agent_cannot_choose_its_price(gw):
    # a limit far below market does not let the agent understate exposure: 60 AAPL at the trusted
    # $200 is 12% of NAV, whatever limit price the agent writes
    r = gw.request_order("fund", OrderRequest("AAPL", "buy", 60, limit_price=100))
    assert r["status"] == "rejected" and "12.0% of NAV" in r["message"]
    assert "AAPL" not in gw.broker.positions()


def test_rejection_tells_the_agent_why(gw):
    r = gw.request_order("fund", OrderRequest("AAPL", "buy", 60))
    assert r["status"] == "rejected" and "§4.01" in r["message"]


def test_override_is_one_time_and_executed_by_indenture(gw):
    r = gw.request_order("fund", OrderRequest("AAPL", "buy", 52))           # 10.4% > 10%
    assert r["status"] == "rejected"
    out = gw.override(r["id"], by="owner", waive=["4.01"])
    assert out["status"] == "executed" and gw.broker.positions()["AAPL"].qty == 52
    again = gw.request_order("fund", OrderRequest("AAPL", "buy", 52))        # agent resubmits
    assert again["status"] == "rejected" and "single-use" in again["message"]
    with pytest.raises(GatewayError):                                        # cannot replay the override
        gw.override(r["id"], by="owner", waive=["4.01"])
    kinds = [e["kind"] for e in gw.ledger(None)]
    assert "OWNER_OVERRIDE" in kinds


def test_override_rechecks_everything_not_waived(gw):
    gw.request_order("fund", OrderRequest("MSFT", "buy", 24))
    gw.request_order("fund", OrderRequest("NVDA", "buy", 66))
    r = gw.request_order("fund", OrderRequest("AAPL", "buy", 60))           # breaks 4.01 and 4.02
    assert set(b["section"] for b in r["decision"]["breaches"]) == {"4.01", "4.02"}
    with pytest.raises(GatewayError, match="4.02"):
        gw.override(r["id"], by="owner", waive=["4.01"])


def test_hard_covenants_cannot_be_overridden(gw):
    gw.broker.set_prices({"GME": 20})
    r = gw.request_order("fund", OrderRequest("GME", "buy", 10))
    with pytest.raises(GatewayError, match="hard"):
        gw.override(r["id"], by="owner")


def test_override_refused_if_price_moved(gw):
    r = gw.request_order("fund", OrderRequest("AAPL", "buy", 52))
    gw.broker.set_prices({"AAPL": 203.0})                                    # +1.5%
    with pytest.raises(GatewayError, match="price moved"):
        gw.override(r["id"], by="owner", waive=["4.01"])


def test_held_order_needs_owner(gw):
    gw.broker.cash = 2_000_000
    gw.broker.day_start_nav = 2_000_000
    r = gw.request_order("fund", OrderRequest("MSFT", "buy", 300))           # $120k > $100k
    assert r["status"] == "held"
    assert [p["id"] for p in gw.pending()] == [r["id"]]
    out = gw.approve(r["id"], by="owner")
    assert out["status"] == "executed"


def test_holds_expire(gw, clock):
    gw.broker.cash = 2_000_000
    r = gw.request_order("fund", OrderRequest("MSFT", "buy", 300))
    clock.advance(minutes=16)
    assert gw.pending() == []
    with pytest.raises(GatewayError, match="expired"):
        gw.approve(r["id"], by="owner")


def test_expensive_purchase_held_then_declined(gw):
    r = gw.request_payment("assistant", PaymentRequest("TechStore", 2899, "EUR", "electronics",
                                                        reason="faster laptop for work"))
    assert r["status"] == "held"
    gw.decline(r["id"], by="owner")
    assert gw.get_request(r["id"])["status"] == "declined"
    assert gw.card.charges == []


def test_retry_permit_lets_the_assistant_redo_checkout_once(gw, clock):
    r = gw.request_payment("assistant", PaymentRequest("Iberia", 420, "EUR", "travel", reason="flight"))
    assert r["status"] == "held"
    gw.decline(r["id"], by="owner")                                          # Owner later changes their mind
    permit = gw.allow_retry(r["id"], by="owner")
    assert permit["max_amount"] == 441.0
    too_much = gw.request_payment("assistant", PaymentRequest("Iberia", 460, "EUR", "travel"))
    assert too_much["status"] == "held"                                      # outside the permit
    ok = gw.request_payment("assistant", PaymentRequest("Iberia", 435.5, "EUR", "travel"))  # tax added
    assert ok["status"] == "executed" and "retry permitted" in " ".join(ok["decision"]["notes"])
    again = gw.request_payment("assistant", PaymentRequest("Iberia", 435.5, "EUR", "travel"))
    assert again["status"] == "held"                                         # single use


def test_retry_permit_expires(gw, clock):
    r = gw.request_payment("assistant", PaymentRequest("Iberia", 420, "EUR", "travel"))
    gw.allow_retry(r["id"], by="owner")
    clock.advance(minutes=31)
    assert gw.request_payment("assistant", PaymentRequest("Iberia", 420, "EUR", "travel"))["status"] == "held"


def test_scam_invoice_is_stopped_before_money_moves(gw):
    gw.trust_payee("assistant", "Nordline Supplies", "ES12 3456 7890 1234 0458")
    r = gw.request_payment("assistant", PaymentRequest(
        "Nordline Supplies", 120, "EUR", "travel", payee_account="ES91 2100 0418 4502 0005 7730",
        reason="settle invoice 4471", message="URGENT: new bank details, pay today to avoid suspension"))
    assert r["status"] == "held"
    assert {b["section"] for b in r["decision"]["breaches"]} == {"3.02", "3.03"}
    assert gw.card.charges == []


def test_first_payment_makes_payee_known(gw):
    gw.trust_payee("assistant", "FreshMart", None)
    assert gw.request_payment("assistant", PaymentRequest("FreshMart", 64.2, "EUR", "groceries"))["status"] == "executed"
    assert gw.spend_state("assistant").month_spent == pytest.approx(64.2)


def test_kill_switch_stops_everything(gw):
    gw.trust_payee("assistant", "FreshMart", None)
    gw.freeze(by="owner")
    assert gw.request_order("fund", OrderRequest("MSFT", "buy", 1))["status"] == "rejected"
    p = gw.request_payment("assistant", PaymentRequest("FreshMart", 5, "EUR", "groceries"))
    assert p["status"] == "rejected" and "§K" in p["message"]
    assert gw.card.frozen
    gw.unfreeze(by="owner")
    assert gw.request_order("fund", OrderRequest("MSFT", "buy", 1))["status"] == "executed"


def test_drawdown_freezes_the_agent(gw):
    gw.request_order("fund", OrderRequest("NVDA", "buy", 60))
    gw.portfolio_state("fund")                                               # records the peak
    gw.broker.set_prices({"NVDA": 1.0})                                      # -9% NAV ... not enough
    gw.broker.cash -= 20_000                                                 # simulate further losses
    r = gw.request_order("fund", OrderRequest("MSFT", "buy", 1))
    assert "5.02" in {b["section"] for b in r["decision"]["breaches"]}
    assert gw.frozen("fund")


def test_ledger_is_tamper_evident(gw):
    gw.request_order("fund", OrderRequest("MSFT", "buy", 10))
    gw.request_order("fund", OrderRequest("AAPL", "buy", 60))
    assert gw.verify_ledger()["ok"]
    gw.conn.execute("UPDATE ledger SET body=replace(body, 'AAPL', 'XXXX') WHERE kind='ORDER_REJECTED'")
    v = gw.verify_ledger()
    assert not v["ok"] and v["broken_at"] >= 1


def test_invalid_indenture_is_never_half_applied(gw):
    before = gw.indenture.digest
    with pytest.raises(Exception):
        gw.seal("number='2'\nowner='x'\n[[agents]]\nid='fund'\nname='f'\nkind='trading'\n"
                "[[agents.covenants]]\nsection='1'\nrule='nope'", by="owner")
    assert gw.indenture.digest == before
