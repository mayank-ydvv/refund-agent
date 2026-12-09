import json
import logging

import pytest
import stripe

from agent import log


def test_failure_logs_type_and_status_but_not_the_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    log.configure(logging.INFO)
    exc = stripe.AuthenticationError("Invalid API Key provided: sk_test_secret", http_status=401)
    log.failure("stripe.refund_failed", "t-1", exc, order_id="1004")
    entry = json.loads(capsys.readouterr().err.strip())
    assert entry["thread_id"] == "t-1"
    assert entry["error_type"] == "AuthenticationError"
    assert entry["status"] == 401
    assert "sk_test" not in json.dumps(entry)
