"""Stripe (test mode) refunds. The idempotency key is always `refund-{order_id}`."""

from dataclasses import dataclass

import stripe

TIMEOUT_S = 10
MAX_RETRIES = 2
COUNTS_AS_REFUNDED = frozenset({"succeeded", "pending", "requires_action"})


@dataclass(frozen=True)
class StripeRefund:
    id: str
    amount: int
    status: str


def refund_idempotency_key(order_id: str) -> str:
    return f"refund-{order_id}"


def make_client(api_key: str, http_client: stripe.HTTPClient | None = None) -> stripe.StripeClient:
    """SDK retries reuse the same idempotency key, so a retry can never refund twice."""
    return stripe.StripeClient(
        api_key,
        max_network_retries=MAX_RETRIES,
        http_client=http_client or stripe.HTTPXClient(timeout=TIMEOUT_S),
    )


async def create_refund(
    client: stripe.StripeClient, payment_intent: str, amount: int, order_id: str, rule: str
) -> StripeRefund:
    refund = await client.v1.refunds.create_async(
        params={
            "payment_intent": payment_intent,
            "amount": amount,
            "reason": "requested_by_customer",
            "metadata": {"order_id": order_id, "rule": rule},
        },
        options={"idempotency_key": refund_idempotency_key(order_id)},
    )
    return StripeRefund(id=refund.id, amount=refund.amount, status=refund.status or "")


async def get_refunds(client: stripe.StripeClient, payment_intent: str) -> list[StripeRefund]:
    page = await client.v1.refunds.list_async(
        params={"payment_intent": payment_intent, "limit": 100}
    )
    return [StripeRefund(id=r.id, amount=r.amount, status=r.status or "") for r in page.data]


def refunded_total(refunds: list[StripeRefund]) -> int:
    return sum(r.amount for r in refunds if r.status in COUNTS_AS_REFUNDED)
