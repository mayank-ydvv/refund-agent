from urllib.parse import parse_qs

import httpx
import pytest
import respx
import stripe

from agent.tools.stripe_client import (
    StripeRefund,
    create_refund,
    get_refunds,
    make_client,
    refunded_total,
)

REFUNDS_URL = "https://api.stripe.com/v1/refunds"


def refund_json(**overrides: object) -> dict[str, object]:
    return {"id": "re_1", "object": "refund", "amount": 19_900, "status": "succeeded", **overrides}


@respx.mock
async def test_create_refund_sends_idempotency_key_amount_and_metadata() -> None:
    route = respx.post(REFUNDS_URL).respond(json=refund_json())
    result = await create_refund(
        make_client("sk_test_x"), "pi_123", 19_900, "1043", "all_rules_passed"
    )
    assert result == StripeRefund(id="re_1", amount=19_900, status="succeeded")
    request = route.calls[0].request
    assert request.headers["Idempotency-Key"] == "refund-1043"
    form = parse_qs(request.content.decode())
    assert form["payment_intent"] == ["pi_123"]
    assert form["amount"] == ["19900"]
    assert form["reason"] == ["requested_by_customer"]
    assert form["metadata[order_id]"] == ["1043"]
    assert form["metadata[rule]"] == ["all_rules_passed"]


@respx.mock
async def test_network_retry_reuses_the_same_idempotency_key() -> None:
    route = respx.post(REFUNDS_URL).mock(
        side_effect=[httpx.ConnectError("reset"), httpx.Response(200, json=refund_json())]
    )
    await create_refund(make_client("sk_test_x"), "pi_123", 100, "1043", "r")
    keys = {call.request.headers["Idempotency-Key"] for call in route.calls}
    assert route.call_count == 2
    assert keys == {"refund-1043"}


@respx.mock
async def test_stripe_error_propagates() -> None:
    respx.post(REFUNDS_URL).respond(
        400, json={"error": {"type": "invalid_request_error", "message": "already refunded"}}
    )
    with pytest.raises(stripe.InvalidRequestError, match="already refunded"):
        await create_refund(make_client("sk_test_x"), "pi_123", 100, "1043", "r")


@respx.mock
async def test_get_refunds_and_total_skip_failed_and_canceled() -> None:
    route = respx.get(REFUNDS_URL).respond(
        json={
            "object": "list",
            "url": "/v1/refunds",
            "has_more": False,
            "data": [
                refund_json(id="re_1", amount=1_000, status="succeeded"),
                refund_json(id="re_2", amount=2_000, status="pending"),
                refund_json(id="re_3", amount=4_000, status="failed"),
                refund_json(id="re_4", amount=8_000, status="canceled"),
            ],
        }
    )
    refunds = await get_refunds(make_client("sk_test_x"), "pi_123")
    assert [r.id for r in refunds] == ["re_1", "re_2", "re_3", "re_4"]
    assert refunded_total(refunds) == 3_000
    assert route.calls[0].request.url.params["payment_intent"] == "pi_123"
