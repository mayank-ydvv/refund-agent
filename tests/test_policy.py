from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from agent.policy import (
    Decision,
    LineItem,
    Order,
    PolicyConfig,
    Reason,
    RefundRequest,
    check_policy,
)

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
EMAIL = "asha@example.com"
SCHEMA_DEFAULTS: dict[str, Any] = {
    "auto_refund_enabled": True,
    "auto_limit_cents": 200_000,
    "window_days": 30,
    "max_refunds_30d": 2,
    "non_refundable_types": ["gift_card", "final_sale", "perishable"],
}
CFG = PolicyConfig.from_mapping(SCHEMA_DEFAULTS)


def item(price: int = 100_000, qty: int = 1, discount: int = 0, kind: str = "apparel") -> LineItem:
    return LineItem(product_type=kind, price=price, quantity=qty, discount=discount)


def order(
    items: tuple[LineItem, ...] = (),
    shipping: int = 5_000,
    status: str = "paid",
    delivered_days_ago: float | None = 5,
    cancelled: bool = False,
    email: str = EMAIL,
) -> Order:
    delivered = None if delivered_days_ago is None else NOW - timedelta(days=delivered_days_ago)
    return Order(
        order_id="1043",
        email=email,
        financial_status=status,
        cancelled_at=NOW - timedelta(days=1) if cancelled else None,
        delivered_at=delivered,
        line_items=items or (item(),),
        shipping=shipping,
    )


def decide(
    o: Order | None = None,
    reason: Reason = "damaged",
    requested: int | None = None,
    email: str = EMAIL,
    history: int = 0,
    prior: int = 0,
    cfg: PolicyConfig = CFG,
) -> Decision:
    req = RefundRequest(email=email, reason=reason, requested_amount=requested)
    return check_policy(o or order(), req, history, prior, cfg, NOW)


def cfg_with(**overrides: Any) -> PolicyConfig:
    return PolicyConfig.from_mapping({**SCHEMA_DEFAULTS, **overrides})


# --- happy path -------------------------------------------------------------------------------


def test_all_rules_pass_refunds_lines_plus_shipping_for_damaged() -> None:
    assert decide() == Decision("refund", 105_000, 105_000, "all_rules_passed")


# --- rule 1: identity -------------------------------------------------------------------------


def test_identity_mismatch_rejects() -> None:
    assert decide(email="someone@else.com") == Decision("reject", 0, 105_000, "identity_mismatch")


def test_identity_ignores_case_and_surrounding_spaces() -> None:
    assert decide(email="  Asha@Example.COM ").outcome == "refund"


def test_identity_checked_before_everything_else() -> None:
    assert decide(order(status="refunded"), email="x@y.com").rule == "identity_mismatch"


# --- rule 2: already refunded -----------------------------------------------------------------


def test_shopify_refunded_status_rejects() -> None:
    assert decide(order(status="refunded")).rule == "already_refunded"


def test_prior_refunds_equal_to_order_total_rejects() -> None:
    assert decide(prior=105_000).rule == "already_refunded"


def test_prior_refunds_one_below_total_leaves_one_unit() -> None:
    assert decide(prior=104_999) == Decision("refund", 1, 1, "all_rules_passed")


# --- rule 3: paid and not cancelled -----------------------------------------------------------


@pytest.mark.parametrize("status", ["pending", "authorized", "voided", "partially_paid"])
def test_unpaid_statuses_reject(status: str) -> None:
    assert decide(order(status=status)).rule == "not_paid"


def test_cancelled_order_rejects_even_if_paid() -> None:
    assert decide(order(cancelled=True)).rule == "not_paid"


def test_partially_refunded_order_can_still_refund_the_rest() -> None:
    d = decide(order(status="partially_refunded"), prior=5_000)
    assert d == Decision("refund", 100_000, 100_000, "all_rules_passed")


# --- rule 4: delivered ------------------------------------------------------------------------


def test_not_delivered_yet_rejects() -> None:
    assert decide(order(delivered_days_ago=None)).rule == "not_delivered_yet"


def test_not_delivered_claim_on_undelivered_order_goes_to_review() -> None:
    d = decide(order(delivered_days_ago=None), reason="not_delivered")
    assert d == Decision("review", 100_000, 100_000, "delivery_dispute")


# --- rule 5: return window --------------------------------------------------------------------


def test_day_30_is_inside_window() -> None:
    assert decide(order(delivered_days_ago=30)).outcome == "refund"


def test_day_30_and_23_hours_still_counts_as_day_30() -> None:
    assert decide(order(delivered_days_ago=30 + 23 / 24)).outcome == "refund"


def test_day_31_is_outside_window() -> None:
    assert decide(order(delivered_days_ago=31)).rule == "outside_window"


def test_window_follows_config() -> None:
    assert decide(order(delivered_days_ago=8), cfg=cfg_with(window_days=7)).rule == "outside_window"


# --- rule 6: eligible amount ------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["gift_card", "final_sale", "perishable"])
def test_non_refundable_only_order_rejects(kind: str) -> None:
    d = decide(order(items=(item(kind=kind),)), reason="changed_mind")
    assert d == Decision("reject", 0, 0, "non_refundable")


def test_non_refundable_item_with_shipping_still_refunds_shipping_when_damaged() -> None:
    d = decide(order(items=(item(kind="gift_card"),)), reason="damaged")
    assert d == Decision("refund", 5_000, 5_000, "all_rules_passed")


def test_mixed_order_refunds_only_refundable_lines() -> None:
    o = order(items=(item(price=40_000), item(price=60_000, kind="final_sale")))
    assert decide(o, reason="changed_mind") == Decision(
        "refund", 40_000, 40_000, "all_rules_passed"
    )


def test_prior_partial_refund_that_used_up_refundable_part_rejects() -> None:
    o = order(items=(item(price=40_000), item(price=60_000, kind="final_sale")), shipping=0)
    assert decide(o, prior=40_000).rule == "non_refundable"


def test_line_discount_is_subtracted_once_per_line() -> None:
    o = order(items=(item(price=30_000, qty=3, discount=9_000),), shipping=0)
    assert decide(o).amount == 81_000


def test_discount_larger_than_line_never_goes_negative() -> None:
    o = order(items=(item(price=10_000, discount=15_000), item(price=20_000)), shipping=0)
    assert decide(o).amount == 20_000


# --- shipping inclusion -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reason", "expected"),
    [("damaged", 105_000), ("wrong_item", 105_000), ("changed_mind", 100_000), ("other", 100_000)],
)
def test_shipping_only_for_damaged_or_wrong_item(reason: Reason, expected: int) -> None:
    assert decide(reason=reason).amount == expected


# --- requested amount -------------------------------------------------------------------------


def test_requested_below_eligible_is_honoured() -> None:
    assert decide(requested=20_000) == Decision("refund", 20_000, 105_000, "all_rules_passed")


def test_requested_above_eligible_is_capped() -> None:
    assert decide(requested=9_999_900).amount == 105_000


def test_requested_zero_means_full_eligible() -> None:
    assert decide(requested=0).amount == 105_000


# --- rule 7: frequent refunder ----------------------------------------------------------------


def test_one_recent_refund_is_fine() -> None:
    assert decide(history=1).outcome == "refund"


def test_hitting_refund_limit_goes_to_review() -> None:
    assert decide(history=2) == Decision("review", 105_000, 105_000, "frequent_refunder")


# --- rule 8: auto limit -----------------------------------------------------------------------


def test_amount_exactly_at_limit_auto_refunds() -> None:
    o = order(items=(item(price=195_000),))
    assert decide(o) == Decision("refund", 200_000, 200_000, "all_rules_passed")


def test_amount_one_over_limit_goes_to_review() -> None:
    o = order(items=(item(price=195_001),))
    assert decide(o) == Decision("review", 200_001, 200_001, "over_limit")


def test_partial_request_under_limit_on_high_value_order_auto_refunds() -> None:
    o = order(items=(item(price=1_500_000),))
    assert decide(o, requested=50_000) == Decision("refund", 50_000, 1_505_000, "all_rules_passed")


# --- rule 9: delivery dispute -----------------------------------------------------------------


def test_not_delivered_claim_on_delivered_order_goes_to_review() -> None:
    d = decide(reason="not_delivered")
    assert d == Decision("review", 100_000, 100_000, "delivery_dispute")


# --- rule 10: kill switch ---------------------------------------------------------------------


def test_kill_switch_sends_auto_refunds_to_review() -> None:
    d = decide(cfg=cfg_with(auto_refund_enabled=False))
    assert d == Decision("review", 105_000, 105_000, "auto_refund_disabled")


@pytest.mark.parametrize("raw", ["true", "false", 1, None])
def test_kill_switch_only_off_for_real_true(raw: object) -> None:
    assert cfg_with(auto_refund_enabled=raw).auto_refund_enabled is False


def test_kill_switch_does_not_turn_rejects_into_reviews() -> None:
    d = decide(order(delivered_days_ago=40), cfg=cfg_with(auto_refund_enabled=False))
    assert d.rule == "outside_window"


# --- models enforce integer money and aware datetimes -----------------------------------------


@pytest.mark.parametrize("price", [199.0, 199.5, "199", -1])
def test_line_item_rejects_non_integer_or_negative_money(price: object) -> None:
    with pytest.raises(ValidationError):
        LineItem(product_type="apparel", price=price, quantity=1)


def test_order_rejects_naive_datetimes() -> None:
    with pytest.raises(ValidationError):
        Order(
            order_id="1",
            email=EMAIL,
            financial_status="paid",
            delivered_at=datetime(2026, 11, 1),
            line_items=(item(),),
        )


def test_request_rejects_unknown_reason_and_float_amount() -> None:
    with pytest.raises(ValidationError):
        RefundRequest(email=EMAIL, reason="because", requested_amount=None)
    with pytest.raises(ValidationError):
        RefundRequest(email=EMAIL, reason="damaged", requested_amount=10.0)
