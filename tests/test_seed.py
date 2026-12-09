"""Offline checks of the seed design: counts, price bands, payloads, and expected rules."""

from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from agent.policy import LineItem, Order, PolicyConfig, RefundRequest, check_policy
from scripts.seed import CATALOG, SHIPPING, Scenario, money, order_payload, scenarios

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
CFG = PolicyConfig(True, 200_000, 30, 2, frozenset({"gift_card", "final_sale", "perishable"}))
SCENARIOS = scenarios()


def as_order(sc: Scenario, number: str) -> Order:
    """What the Shopify client should map the seeded order to."""
    items = [
        LineItem(product_type=CATALOG[p].product_type, price=CATALOG[p].price, quantity=q)
        for p, q in sc.items
    ]
    if sc.discount:  # single fixed discount, put on the first line for this offline check
        first = items[0]
        items[0] = first.model_copy(update={"discount": sc.discount})
    delivered = None if sc.delivered_days_ago is None else NOW - timedelta(sc.delivered_days_ago)
    return Order(
        order_id=number,
        email=sc.email,
        financial_status="paid" if sc.paid else "pending",
        cancelled_at=NOW if sc.cancelled else None,
        delivered_at=delivered,
        line_items=tuple(items),
        shipping=SHIPPING,
    )


def test_about_fifty_unique_scenarios() -> None:
    keys = [sc.key for sc in SCENARIOS]
    assert 45 <= len(keys) <= 55
    assert len(set(keys)) == len(keys)


def test_category_counts_match_spec() -> None:
    counts = Counter(sc.key.rsplit("-", 1)[0] for sc in SCENARIOS)
    assert counts["normal"] == 25
    assert counts["high"] == 5
    assert counts["old"] == 4
    assert counts["nonref"] == 3
    assert counts["mixed"] == 3
    assert counts["refunded"] == 2
    assert counts["unfulfilled"] == 2
    assert sum(1 for sc in SCENARIOS if not sc.paid or sc.cancelled) == 2


def test_every_policy_rule_is_covered() -> None:
    rules = {sc.expected_rule for sc in SCENARIOS}
    assert rules >= {
        "all_rules_passed", "over_limit", "outside_window", "non_refundable",
        "frequent_refunder", "already_refunded", "not_paid", "not_delivered_yet",
        "delivery_dispute",
    }  # fmt: skip


def test_price_bands() -> None:
    for sc in SCENARIOS:
        lines = sc.total - SHIPPING + sc.discount
        if sc.key.startswith("normal"):
            assert 19_900 <= lines <= 199_900, sc.key
            assert 1 <= (sc.delivered_days_ago or 0) <= 25, sc.key
        if sc.key.startswith("high"):
            assert 250_000 <= lines <= 1_500_000, sc.key


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda sc: sc.key)
def test_scenario_produces_its_expected_rule(sc: Scenario) -> None:
    email_refunds = Counter(s.email for s in SCENARIOS if s.prior_full_refund)
    prior = sc.total if sc.prior_full_refund else 0
    req = RefundRequest(email=sc.email, reason=sc.reason)
    decision = check_policy(as_order(sc, "1001"), req, email_refunds[sc.email], prior, CFG, NOW)
    assert decision.rule == sc.expected_rule


def test_paid_payload_has_matching_transaction_metafield_and_tags() -> None:
    sc = next(s for s in SCENARIOS if s.discount)
    variants = {k: i for i, k in enumerate(CATALOG, start=100)}
    order = order_payload(sc, variants, "pi_123", NOW)["order"]
    assert order["financial_status"] == "paid"
    assert order["transactions"][0]["amount"] == money(sc.total)
    assert order["transactions"][0]["authorization"] == "pi_123"
    assert order["discount_codes"][0]["amount"] == money(sc.discount)
    assert order["tags"] == f"seed, seed:{sc.key}"
    assert order["note_attributes"] == [{"name": "payment_intent", "value": "pi_123"}]
    meta = order["metafields"][0]
    assert (meta["namespace"], meta["key"], meta["type"]) == (
        "refund_agent",
        "delivered_at",
        "date_time",
    )
    assert datetime.fromisoformat(meta["value"]) == (
        NOW - timedelta(days=sc.delivered_days_ago or 0)
    ).replace(microsecond=0)
    assert order["send_receipt"] is False


def test_unpaid_undelivered_payload_has_no_transaction_or_metafield() -> None:
    sc = next(s for s in SCENARIOS if not s.paid)
    order = order_payload(sc, dict.fromkeys(CATALOG, 1), "pi_x", NOW)["order"]
    assert order["financial_status"] == "pending"
    assert "transactions" not in order
    assert "metafields" not in order


@pytest.mark.parametrize(("cents", "text"), [(19_900, "199.00"), (5, "0.05"), (100_050, "1000.50")])
def test_money_formatting(cents: int, text: str) -> None:
    assert money(cents) == text
