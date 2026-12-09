"""Graph state. Everything here is JSON-friendly so the Postgres checkpointer can store it."""

from typing import Any, TypedDict

from agent.policy import Outcome, Reason


class State(TypedDict, total=False):
    thread_id: str
    text: str
    email: str
    order_id: str | None
    reason: Reason
    requested_amount: int | None
    order: dict[str, Any]  # Order.model_dump(mode="json") + "payment_intent"
    history_30d: int
    prior_refunded: int
    decision: Outcome
    amount: int
    eligible: int
    rule: str
    reviewed_by: str | None
    refund_id: str | None
    error: str | None
    message: str
