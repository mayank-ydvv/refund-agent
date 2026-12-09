"""Stripe webhook: signature checks and refund status reconciliation."""

import hashlib
import hmac
import json
import time
from typing import Any

import pytest

from db.repo import RefundRow, RefundStatus
from tests.fakes import EMAIL, FakeLLM, FakeRepo
from tests.test_api import app_with

SECRET = "whsec_abc"  # conftest TEST_ENV


def ours(status: RefundStatus) -> RefundRow:
    """Our row for order 1004, already linked to Stripe refund re_1."""
    return RefundRow("1004", EMAIL, 100, status, "t1", stripe_refund_id="re_1")


def sign(payload: bytes, secret: str = SECRET, at: int | None = None) -> str:
    """Stripe's scheme: v1 = HMAC-SHA256(secret, f"{t}.{payload}")."""
    t = int(time.time()) if at is None else at
    digest = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={digest}"


def event(kind: str = "refund.updated", **refund: Any) -> bytes:
    obj = {"id": "re_1", "object": "refund", "status": "succeeded", **refund}
    body = {"id": "evt_1", "object": "event", "type": kind, "data": {"object": obj}}
    return json.dumps(body).encode()


def post(payload: bytes, signature: str | None) -> Any:
    headers = {"content-type": "application/json"}
    if signature is not None:
        headers["Stripe-Signature"] = signature
    with app_with(FakeLLM()) as c:
        return c.post("/webhooks/stripe", content=payload, headers=headers)


@pytest.mark.parametrize(
    "signature",
    [
        None,
        "garbage",
        sign(event(), secret="whsec_wrong"),
        sign(event(), at=int(time.time()) - 3600),  # replayed: outside the 5-minute tolerance
    ],
)
def test_bad_signatures_are_rejected(
    env: dict[str, str], api_repo: FakeRepo, signature: str | None
) -> None:
    api_repo.refunds["1004"] = ours("refunded")
    resp = post(event(status="failed"), signature)
    assert resp.status_code == 400
    assert api_repo.refunds["1004"].status == "refunded"


def test_tampered_body_is_rejected(env: dict[str, str], api_repo: FakeRepo) -> None:
    signature = sign(event(status="succeeded"))
    assert post(event(status="failed"), signature).status_code == 400


def test_failed_refund_is_reconciled_and_audited(env: dict[str, str], api_repo: FakeRepo) -> None:
    api_repo.refunds["1004"] = ours("refunded")
    payload = event(status="failed", metadata={"order_id": "1004"})
    resp = post(payload, sign(payload))
    assert resp.json() == {"received": True, "handled": True}
    assert api_repo.refunds["1004"].status == "failed"
    assert api_repo.audit[-1] == (
        "t1",
        "webhook",
        {"event": "refund.updated", "stripe_status": "failed", "status": "failed"},
    )


def test_refund_stuck_in_refunding_is_recovered_by_order(
    env: dict[str, str], api_repo: FakeRepo
) -> None:
    api_repo.refunds["1004"] = RefundRow("1004", EMAIL, 100, "refunding", "t1")
    payload = event("charge.refund.updated", id="re_7", metadata={"order_id": "1004"})
    assert post(payload, sign(payload)).json()["handled"] is True
    row = api_repo.refunds["1004"]
    assert (row.status, row.stripe_refund_id) == ("refunded", "re_7")


@pytest.mark.parametrize(
    "payload",
    [
        event("payment_intent.succeeded"),
        event(status="unknown_future_status"),
        event(id="re_not_ours"),
    ],
)
def test_other_events_are_acknowledged_but_ignored(
    env: dict[str, str], api_repo: FakeRepo, payload: bytes
) -> None:
    resp = post(payload, sign(payload))
    assert resp.status_code == 200
    assert resp.json() == {"received": True, "handled": False}


def test_late_pending_event_cannot_undo_a_failure(env: dict[str, str], api_repo: FakeRepo) -> None:
    api_repo.refunds["1004"] = ours("failed")
    stale = event(status="pending")
    assert post(stale, sign(stale)).json()["handled"] is False
    assert api_repo.refunds["1004"].status == "failed"
