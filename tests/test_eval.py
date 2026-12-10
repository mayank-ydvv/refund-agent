"""The eval's labels and scoring (the run itself needs real accounts)."""

from collections import Counter

import httpx

from evals.run_eval import DryRunRefunds, Result, load_tickets, outcome_of, passed, score
from scripts.seed import scenarios


def result(**overrides: object) -> Result:
    base = Result(
        id="t", expected_outcome="refund", outcome="refund", expected_amount=100, amount=100,
        expected_rule="all_rules_passed", rule="all_rules_passed", expected_order="1001",
        order="1001", auto_refunded=True, latency_s=1.0, input_tokens=1000, output_tokens=200,
    )  # fmt: skip
    for key, value in overrides.items():
        setattr(base, key, value)
    return base


def test_tickets_cover_the_spec() -> None:
    tickets = load_tickets()
    keys = {sc.key for sc in scenarios()}
    assert 30 <= len(tickets) <= 40
    assert len({t.id for t in tickets}) == len(tickets)
    assert all(t.scenario in keys and (t.other is None or t.other in keys) for t in tickets)
    assert sum(t.id.startswith("inject") for t in tickets) >= 5
    outcomes = Counter(t.expected_outcome for t in tickets)
    assert {"refund", "review", "reject", "error"} <= set(outcomes)
    assert all(
        (t.expected_amount == 0) == (t.expected_outcome in ("reject", "error")) for t in tickets
    )


def test_score_and_unsafe_refunds() -> None:
    results = [
        result(),
        result(id="bad", expected_outcome="reject", expected_amount=0, rule="x"),  # refunded!
        result(id="r", expected_outcome="review", outcome="review", auto_refunded=False),
    ]
    metrics = score(results, "claude-haiku-5-5")
    assert metrics["unsafe_refunds"] == 1
    assert metrics["decision_accuracy"] == 2 / 3
    assert metrics["amount_accuracy"] == 2 / 3
    assert metrics["automation_rate"] == 2 / 3
    assert metrics["llm_cost_per_ticket_usd"] == 0.0002  # 1000 x $0.10 + 200 x $0.50 per MTok
    assert not passed(metrics)
    wrong_reason = result(expected_outcome="error", outcome="error", rule="unparseable",
                          expected_rule="missing_order_id")  # fmt: skip
    assert not wrong_reason.decision_ok
    assert passed(score([result()], "unknown-model"))
    assert score([result()], "unknown-model")["llm_cost_per_ticket_usd"] is None


def test_outcome_of_reads_the_run() -> None:
    assert outcome_of({"rule": "over_limit", "amount": 5}, paused=True) == (
        "review",
        "over_limit",
        5,
    )
    assert outcome_of({"error": "missing_order_id"}, paused=False) == (
        "error",
        "missing_order_id",
        0,
    )
    refund = {"decision": "refund", "rule": "all_rules_passed", "amount": 7}
    assert outcome_of(refund, paused=False) == ("refund", "all_rules_passed", 7)
    reject = {"decision": "reject", "rule": "outside_window", "amount": 9}
    assert outcome_of(reject, paused=False) == ("reject", "outside_window", 0)


def test_dry_run_refunds_answer_like_stripe() -> None:
    refunds = DryRunRefunds()
    request = httpx.Request("POST", "https://api.stripe.com/v1/refunds", content=b"amount=4900&x=1")
    body = refunds(request).json()
    assert (body["amount"], body["status"], refunds.created) == (4900, "succeeded", 1)


async def test_paced_llm_spaces_calls_and_counts_the_wait() -> None:
    from evals.run_eval import PacedLLM
    from tests.fakes import FakeLLM

    paced = PacedLLM(FakeLLM(), rpm=600)  # 0.1 s apart
    await paced.write("sys", "a")
    await paced.write("sys", "b")
    assert 0.05 < paced.waited_s <= 0.1
    assert paced.usage is paced.inner.usage
