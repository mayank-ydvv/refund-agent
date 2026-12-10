"""The whole graph end to end with fakes: every branch, plus interrupt -> resume."""

from typing import Any
from urllib.parse import parse_qs

import respx
from langgraph.checkpoint.memory import InMemorySaver

from agent.graph import Graph, build_graph, resume_ticket, start_ticket
from agent.llm import LLMError
from agent.nodes import Nodes
from tests.fakes import EMAIL, FakeLLM, FakeRepo, FakeShopify, make_deps, make_order, parsed

REFUNDS_URL = "https://api.stripe.com/v1/refunds"
NO_REFUNDS = {"object": "list", "data": [], "has_more": False}
HAPPY_PATH = ["parse", "fetch_order", "verify", "policy", "refund", "notify"]


def graph_for(llm: FakeLLM, price: int = 69_900) -> Graph:
    shopify = FakeShopify(orders={"1004": make_order(price=price)})
    return build_graph(Nodes(make_deps(shopify, llm)), InMemorySaver())


def stripe_refund(amount: int) -> dict[str, Any]:
    return {"id": "re_1", "object": "refund", "amount": amount, "status": "succeeded"}


def refunded_amounts(route: respx.Route) -> list[str]:
    return [parse_qs(c.request.content.decode())["amount"][0] for c in route.calls]


@respx.mock
async def test_auto_refund(fake_repo: FakeRepo) -> None:
    respx.get(REFUNDS_URL).respond(json=NO_REFUNDS)
    create = respx.post(REFUNDS_URL).respond(json=stripe_refund(74_900))
    result = await start_ticket(graph_for(FakeLLM(parses=[parsed()])), "#1004 broke", EMAIL)
    assert result["status"] == "refunded"
    assert result["amount"] == 74_900
    assert result["message"].startswith("LLM reply")
    assert refunded_amounts(create) == ["74900"]
    assert fake_repo.nodes_run() == HAPPY_PATH
    assert fake_repo.refunds["1004"].status == "refunded"


@respx.mock
async def test_reject_moves_no_money(fake_repo: FakeRepo) -> None:
    respx.get(REFUNDS_URL).respond(json=NO_REFUNDS)
    create = respx.post(REFUNDS_URL).respond(json=stripe_refund(1))
    result = await start_ticket(graph_for(FakeLLM(parses=[parsed()])), "#1004", "x@evil.com")
    assert result["status"] == "rejected"
    assert "amount" not in result
    assert not create.called
    assert fake_repo.nodes_run() == ["parse", "fetch_order", "verify", "policy", "notify"]


async def test_order_not_found_goes_straight_to_notify(fake_repo: FakeRepo) -> None:
    result = await start_ticket(graph_for(FakeLLM(parses=[parsed("777")])), "#777", EMAIL)
    assert result["status"] == "error"
    assert fake_repo.nodes_run() == ["parse", "fetch_order", "notify"]


async def test_unparseable_text(fake_repo: FakeRepo) -> None:
    llm = FakeLLM(parses=[LLMError("x"), LLMError("y")])
    result = await start_ticket(graph_for(llm), "asdf", EMAIL)
    assert result["status"] == "error"
    assert fake_repo.nodes_run() == ["parse", "notify"]


async def pause_high_value(fake_repo: FakeRepo) -> tuple[Graph, str]:
    graph = graph_for(FakeLLM(parses=[parsed()]), price=500_000)  # over the 2,000 limit
    result = await start_ticket(graph, "#1004 broke", EMAIL)
    assert result["status"] == "pending_review"
    assert result["amount"] == 505_000
    assert "being reviewed" in result["message"]
    assert fake_repo.refunds["1004"].status == "pending_review"
    assert fake_repo.nodes_run()[-1] == "policy"
    return graph, result["thread_id"]


@respx.mock
async def test_review_approve_refunds_through_the_refund_node(fake_repo: FakeRepo) -> None:
    respx.get(REFUNDS_URL).respond(json=NO_REFUNDS)
    create = respx.post(REFUNDS_URL).respond(json=stripe_refund(505_000))
    graph, thread_id = await pause_high_value(fake_repo)
    assert not create.called
    result = await resume_ticket(graph, thread_id, {"approve": True, "by": "maya"})
    assert result["status"] == "refunded"
    assert refunded_amounts(create) == ["505000"]
    row = fake_repo.refunds["1004"]
    assert (row.status, row.reviewed_by) == ("refunded", "maya")
    assert fake_repo.nodes_run()[-3:] == ["human_review", "refund", "notify"]


@respx.mock
async def test_review_approve_lower_amount(fake_repo: FakeRepo) -> None:
    respx.get(REFUNDS_URL).respond(json=NO_REFUNDS)
    create = respx.post(REFUNDS_URL).respond(json=stripe_refund(100_000))
    graph, thread_id = await pause_high_value(fake_repo)
    result = await resume_ticket(graph, thread_id, {"approve": True, "amount": 100_000, "by": "m"})
    assert (result["status"], result["amount"]) == ("refunded", 100_000)
    assert refunded_amounts(create) == ["100000"]


@respx.mock
async def test_review_amount_is_capped_at_eligible(fake_repo: FakeRepo) -> None:
    respx.get(REFUNDS_URL).respond(json=NO_REFUNDS)
    create = respx.post(REFUNDS_URL).respond(json=stripe_refund(505_000))
    graph, thread_id = await pause_high_value(fake_repo)
    await resume_ticket(graph, thread_id, {"approve": True, "amount": 9_999_999, "by": "m"})
    assert refunded_amounts(create) == ["505000"]


@respx.mock
async def test_review_reject(fake_repo: FakeRepo) -> None:
    respx.get(REFUNDS_URL).respond(json=NO_REFUNDS)
    create = respx.post(REFUNDS_URL).respond(json=stripe_refund(1))
    graph, thread_id = await pause_high_value(fake_repo)
    result = await resume_ticket(graph, thread_id, {"approve": False, "by": "maya"})
    assert result["status"] == "rejected"
    assert not create.called
    row = fake_repo.refunds["1004"]
    assert (row.status, row.decision_rule, row.reviewed_by) == (
        "rejected",
        "rejected_by_reviewer",
        "maya",
    )


@respx.mock
async def test_second_ticket_cannot_hijack_a_paused_case(fake_repo: FakeRepo) -> None:
    respx.get(REFUNDS_URL).respond(json=NO_REFUNDS)
    create = respx.post(REFUNDS_URL).respond(json=stripe_refund(505_000))
    graph, thread_id = await pause_high_value(fake_repo)
    other = graph_for(FakeLLM(parses=[parsed()]), price=500_000)
    second = await start_ticket(other, "#1004 refund me", "x@evil.com")
    assert second["status"] == "rejected"  # identity_mismatch; the paused row stays
    duplicate = graph_for(FakeLLM(parses=[parsed()]), price=500_000)
    third = await start_ticket(duplicate, "#1004 refund me", EMAIL)
    assert third["status"] == "error"  # would go to review too: refund_in_progress
    assert fake_repo.refunds["1004"].thread_id == thread_id  # still the paused case's row
    result = await resume_ticket(graph, thread_id, {"approve": True, "by": "maya"})
    assert result["status"] == "refunded"
    assert create.call_count == 1
