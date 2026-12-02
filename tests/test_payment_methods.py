"""The Owner's payment methods: default, per-method limits, unknown methods, and no card numbers."""
import pytest

from indenture.core.models import PaymentRequest
from indenture.gateway import GatewayError


def pay(amount, payee="FreshMart", method=""):
    return PaymentRequest(payee, amount, "EUR", "groceries", reason="weekly shop", method=method)


def setup_methods(gw):
    gw.trust_payee("assistant", "FreshMart", None)
    visa = gw.add_payment_method("assistant", by="owner", kind="debit", brand="Visa", last4="4821")
    pp = gw.add_payment_method("assistant", by="owner", kind="paypal", email="jayesh@example.com", max_per_purchase=50)
    return visa, pp


def test_without_methods_the_built_in_card_pays(gw):
    gw.trust_payee("assistant", "FreshMart", None)
    r = gw.request_payment("assistant", pay(20))
    assert r["status"] == "executed" and "4821" in r["result"]["card"]


def test_first_method_is_default_and_is_charged(gw):
    visa, pp = setup_methods(gw)
    assert visa.is_default and not pp.is_default
    r = gw.request_payment("assistant", pay(20))
    assert r["status"] == "executed" and r["result"]["card"] == "Visa debit •••• 4821"
    assert r["result"]["method"] == visa.id and "PM" in r["decision"]["passed"]


def test_method_limit_holds_and_owner_approval_pays(gw):
    _, pp = setup_methods(gw)
    ok = gw.request_payment("assistant", pay(30, method=pp.id))
    assert ok["status"] == "executed" and ok["result"]["card"] == "PayPal j•••@example.com"
    held = gw.request_payment("assistant", pay(80, method=pp.id))
    assert held["status"] == "held" and [b["section"] for b in held["decision"]["breaches"]] == ["PM"]
    done = gw.approve(held["id"], by="owner")
    assert done["status"] == "executed" and "PM" in done["decision"]["waived"]


def test_unknown_or_removed_method_is_rejected_and_cannot_be_overridden(gw):
    visa, pp = setup_methods(gw)
    r = gw.request_payment("assistant", pay(20, method="pm_made_up"))
    assert r["status"] == "rejected" and r["decision"]["breaches"][0]["hard"]
    with pytest.raises(GatewayError):
        gw.override(r["id"], by="owner")
    gw.remove_payment_method(pp.id, by="owner")
    assert gw.request_payment("assistant", pay(20, method=pp.id))["status"] == "rejected"


def test_removing_the_default_promotes_the_next(gw):
    visa, pp = setup_methods(gw)
    gw.remove_payment_method(visa.id, by="owner")
    assert gw.methods.default("assistant").id == pp.id
    gw.make_default_method(pp.id, by="owner")
    kinds = [e["kind"] for e in gw.ledger(100)]
    assert "PAYMENT_METHOD_ADDED" in kinds and "PAYMENT_METHOD_REMOVED" in kinds


@pytest.mark.parametrize("digits", ["4111111111111111", "4111 1111 1111 1111", "41111"])
def test_full_card_numbers_are_refused(gw, digits):
    with pytest.raises(GatewayError, match="never"):
        gw.add_payment_method("assistant", by="owner", kind="credit", brand="Visa", last4=digits)
    assert not gw.methods.list("assistant")


def test_paypal_address_is_masked_and_trading_agents_get_no_methods(gw):
    m = gw.add_payment_method("assistant", by="owner", kind="paypal", email="Jayesh@Example.com")
    assert m.account == "j•••@example.com" and "jayesh" not in str(m.to_dict()).lower().replace("j•••", "")
    with pytest.raises(GatewayError):
        gw.add_payment_method("fund", by="owner", kind="debit", brand="Visa", last4="1234")
