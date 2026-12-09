"""Refund policy: the only place that decides whether a refund happens and for how much.

Pure: no I/O, no LLM, no clock. All money is integer minor units (paise/cents).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Cents = Annotated[int, Field(ge=0, strict=True)]
Reason = Literal["damaged", "wrong_item", "not_delivered", "changed_mind", "other"]
Outcome = Literal["refund", "review", "reject"]

PAID_STATUSES = frozenset({"paid", "partially_refunded"})
SHIPPING_REFUND_REASONS = frozenset({"damaged", "wrong_item"})


class LineItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    product_type: str
    price: Cents
    quantity: Annotated[int, Field(ge=0, strict=True)]
    discount: Cents = 0  # discount allocated to this whole line, not per unit

    @property
    def net(self) -> int:
        return max(self.price * self.quantity - self.discount, 0)


class Order(BaseModel):
    model_config = ConfigDict(frozen=True)

    order_id: str
    email: str
    financial_status: str
    cancelled_at: AwareDatetime | None = None
    delivered_at: AwareDatetime | None = None
    line_items: tuple[LineItem, ...]
    shipping: Cents = 0

    @property
    def total(self) -> int:
        return sum(item.net for item in self.line_items) + self.shipping


class RefundRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    email: str
    reason: Reason
    requested_amount: Cents | None = None


@dataclass(frozen=True)
class PolicyConfig:
    auto_refund_enabled: bool
    auto_limit_cents: int
    window_days: int
    max_refunds_30d: int
    non_refundable_types: frozenset[str]

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "PolicyConfig":
        """Build from the `policy_config` table, loaded once per request as {key: value}."""
        return cls(
            auto_refund_enabled=raw["auto_refund_enabled"] is True,  # fail safe: only JSON true
            auto_limit_cents=int(raw["auto_limit_cents"]),
            window_days=int(raw["window_days"]),
            max_refunds_30d=int(raw["max_refunds_30d"]),
            non_refundable_types=frozenset(raw["non_refundable_types"]),
        )


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    amount: int  # minor units; 0 on reject
    eligible: int  # max refundable, minor units
    rule: str  # the rule that decided it


def eligible_amount(order: Order, reason: Reason, prior_refunded: int, cfg: PolicyConfig) -> int:
    """Refundable lines + shipping (damaged/wrong item only) - what was already refunded."""
    lines = sum(
        item.net for item in order.line_items if item.product_type not in cfg.non_refundable_types
    )
    shipping = order.shipping if reason in SHIPPING_REFUND_REASONS else 0
    return max(lines + shipping - prior_refunded, 0)


def refund_amount(requested: int | None, eligible: int) -> int:
    """What the customer asked for, never above eligible; the full eligible amount if unstated."""
    if requested is None or requested <= 0:
        return eligible
    return min(requested, eligible)


def check_policy(
    order: Order,
    req: RefundRequest,
    history_30d: int,
    prior_refunded: int,
    cfg: PolicyConfig,
    now: datetime,
) -> Decision:
    """Apply the rules in order; the first hard failure decides."""
    eligible = eligible_amount(order, req.reason, prior_refunded, cfg)
    amount = refund_amount(req.requested_amount, eligible)

    def reject(rule: str) -> Decision:
        return Decision("reject", 0, eligible, rule)

    def review(rule: str) -> Decision:
        return Decision("review", amount, eligible, rule)

    if req.email.strip().casefold() != order.email.strip().casefold():
        return reject("identity_mismatch")
    if order.financial_status == "refunded" or (order.total > 0 and prior_refunded >= order.total):
        return reject("already_refunded")
    if order.financial_status not in PAID_STATUSES or order.cancelled_at is not None:
        return reject("not_paid")
    if order.delivered_at is None:
        if req.reason == "not_delivered":
            return review("delivery_dispute")
        return reject("not_delivered_yet")
    if (now - order.delivered_at).days > cfg.window_days:
        return reject("outside_window")
    if eligible <= 0:
        return reject("non_refundable")
    if history_30d >= cfg.max_refunds_30d:
        return review("frequent_refunder")
    if amount > cfg.auto_limit_cents:
        return review("over_limit")
    if req.reason == "not_delivered":
        return review("delivery_dispute")
    if not cfg.auto_refund_enabled:
        return review("auto_refund_disabled")
    return Decision("refund", amount, eligible, "all_rules_passed")
