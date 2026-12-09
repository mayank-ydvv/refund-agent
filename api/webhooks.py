"""Stripe webhook: verify the signature, then reconcile refund status in our DB."""

from typing import Any

import stripe
from fastapi import APIRouter, Header, HTTPException, Request

from agent import log
from agent.tools.stripe_client import COUNTS_AS_REFUNDED
from db import repo

REFUND_EVENTS = frozenset({"refund.updated", "charge.refund.updated"})
FAILED_STATUSES = frozenset({"failed", "canceled"})
SETTLED_STATUSES = FAILED_STATUSES | {"succeeded"}  # Stripe won't change these again

router = APIRouter()


def our_status(stripe_status: str) -> repo.FinalStatus | None:
    if stripe_status in COUNTS_AS_REFUNDED:
        return "refunded"
    if stripe_status in FAILED_STATUSES:
        return "failed"
    return None


@router.post("/webhooks/stripe")
async def stripe_webhook(
    request: Request, stripe_signature: str | None = Header(default=None)
) -> dict[str, Any]:
    secret: str = request.app.state.settings.stripe_webhook_secret.get_secret_value()
    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(payload, stripe_signature, secret)
    except (stripe.SignatureVerificationError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid signature") from exc

    if event.type not in REFUND_EVENTS:
        return {"received": True, "handled": False}
    refund: dict[str, Any] = event.data.object.to_dict()  # recursive: metadata is a dict too
    stripe_status = refund.get("status") or ""
    status = our_status(stripe_status)
    if status is None:
        return {"received": True, "handled": False}
    order_id = (refund.get("metadata") or {}).get("order_id")
    async with request.app.state.runtime.pool.connection() as conn:
        settled = stripe_status in SETTLED_STATUSES
        matched = await repo.reconcile_refund(conn, refund["id"], order_id, status, settled)
        if matched:
            payload_out = {
                "event": event.type,
                "stripe_status": refund.get("status"),
                "status": status,
            }
            await repo.append_audit(conn, matched[1], "webhook", payload_out, matched[0])
    if matched:
        log.event("webhook.reconciled", matched[1], order_id=matched[0], status=status)
    return {"received": True, "handled": matched is not None}
