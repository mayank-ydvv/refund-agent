"""API with an in-memory runtime: fake DB, Shopify and LLM; Stripe mocked with respx."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, cast

import pytest
import respx
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from psycopg_pool import AsyncConnectionPool

from agent.graph import build_graph
from agent.nodes import Nodes
from api.deps import RateLimiter, Runtime
from api.main import create_app
from db.repo import RefundRow
from settings import Settings
from tests.fakes import EMAIL, FakeLLM, FakeRepo, FakeShopify, make_deps, make_order, parsed

REFUNDS_URL = "https://api.stripe.com/v1/refunds"
NO_REFUNDS = {"object": "list", "data": [], "has_more": False}
ADMIN = {"X-Admin-Key": "admin-secret"}  # conftest TEST_ENV


class StubConn:
    async def execute(self, query: str) -> None:
        return None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None


class StubPool:
    def __init__(self, db_up: bool = True) -> None:
        self.db_up = db_up

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[StubConn]:
        if not self.db_up:
            raise TimeoutError("db down")
        yield StubConn()


def app_with(llm: FakeLLM, price: int = 69_900, db_up: bool = True) -> TestClient:
    shopify = FakeShopify(orders={"1004": make_order(price=price)})
    graph = build_graph(Nodes(make_deps(shopify, llm)), InMemorySaver())

    @asynccontextmanager
    async def runtime(_: Settings) -> AsyncIterator[Runtime]:
        yield Runtime(pool=cast(AsyncConnectionPool[Any], StubPool(db_up)), graph=graph)

    return TestClient(create_app(runtime))


@pytest.fixture
def stripe_api() -> Iterator[respx.Router]:
    with respx.mock as router:
        router.get(REFUNDS_URL).respond(json=NO_REFUNDS)
        router.post(REFUNDS_URL).respond(
            json={"id": "re_1", "object": "refund", "amount": 505_000, "status": "succeeded"}
        )
        yield router


def ask(c: TestClient, text: str = "#1004 arrived broken", email: str = EMAIL) -> Any:
    return c.post("/refund-requests", json={"text": text, "email": email})


# --- health / startup ---------------------------------------------------------------------


@pytest.mark.parametrize(("db_up", "code"), [(True, 200), (False, 503)])
def test_health(env: dict[str, str], db_up: bool, code: int) -> None:
    with app_with(FakeLLM(), db_up=db_up) as c:
        assert c.get("/health").status_code == code


def test_live_stripe_key_refuses_to_start(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_abc")
    with pytest.raises(ValueError, match="test key"), app_with(FakeLLM()):
        pass


# --- customer endpoints -------------------------------------------------------------------


def test_refund_request_end_to_end(
    env: dict[str, str], api_repo: FakeRepo, stripe_api: respx.Router
) -> None:
    with app_with(FakeLLM(parses=[parsed()])) as c:
        resp = ask(c)
        assert resp.status_code == 200
        body = resp.json()
        assert (body["status"], body["amount"]) == ("refunded", 74_900)
        again = c.get(f"/refund-requests/{body['thread_id']}").json()
    assert again["status"] == "refunded"
    assert again["message"] == body["message"]


@pytest.mark.parametrize(
    "payload",
    [
        {"text": "", "email": EMAIL},
        {"text": "hi", "email": "not-an-email"},
        {"text": "x" * 2001, "email": EMAIL},
        {"text": "hi", "email": EMAIL, "amount": 5},
    ],
)
def test_refund_request_validation(env: dict[str, str], payload: dict[str, Any]) -> None:
    with app_with(FakeLLM()) as c:
        assert c.post("/refund-requests", json=payload).status_code == 422


def test_refund_requests_are_rate_limited(env: dict[str, str], api_repo: FakeRepo) -> None:
    with app_with(FakeLLM(parses=[parsed("777"), parsed("777")])) as c:
        c.app.state.rate_limiter = RateLimiter(limit=2)  # type: ignore[attr-defined]
        assert [ask(c).status_code for _ in range(3)] == [200, 200, 429]


def test_rate_limiter_window_slides() -> None:
    now = [0.0]
    limiter = RateLimiter(limit=2, window_s=60, clock=lambda: now[0])
    assert limiter.allow("ip") and limiter.allow("ip")
    assert not limiter.allow("ip")
    assert limiter.allow("other-ip")
    now[0] = 60.0
    assert limiter.allow("ip")


def test_unknown_request_is_404(env: dict[str, str]) -> None:
    with app_with(FakeLLM()) as c:
        assert c.get("/refund-requests/00000000-0000-0000-0000-000000000000").status_code == 404
        assert c.get("/refund-requests/not-a-uuid").status_code == 422


# --- admin --------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/reviews", "/refunds", "/stats"])
@pytest.mark.parametrize("headers", [{}, {"X-Admin-Key": "wrong"}])
def test_admin_endpoints_need_the_key(
    env: dict[str, str], path: str, headers: dict[str, str]
) -> None:
    with app_with(FakeLLM()) as c:
        assert c.get(path, headers=headers).status_code == 401


def test_review_endpoints_need_the_key(env: dict[str, str]) -> None:
    tid = "00000000-0000-0000-0000-000000000000"
    with app_with(FakeLLM()) as c:
        assert c.get(f"/reviews/{tid}").status_code == 401
        body = {"approve": True, "reviewer": "m"}
        assert c.post(f"/reviews/{tid}", json=body).status_code == 401


def test_review_flow(env: dict[str, str], api_repo: FakeRepo, stripe_api: respx.Router) -> None:
    with app_with(FakeLLM(parses=[parsed()]), price=500_000) as c:
        paused = ask(c).json()
        tid = paused["thread_id"]
        assert paused["status"] == "pending_review"
        assert c.get(f"/refund-requests/{tid}").json()["status"] == "pending_review"

        queue = c.get("/reviews", headers=ADMIN).json()
        assert [item["thread_id"] for item in queue["items"]] == [tid]
        item = queue["items"][0]
        assert (item["decision_rule"], item["amount_cents"]) == ("over_limit", 505_000)

        case = c.get(f"/reviews/{tid}", headers=ADMIN).json()
        assert case["pending"] is True
        assert (case["rule"], case["amount"], case["eligible"]) == ("over_limit", 505_000, 505_000)
        assert case["order"]["total"] == 505_000
        assert [step["node"] for step in case["audit"]] == [
            "parse",
            "fetch_order",
            "verify",
            "policy",
        ]

        decided = c.post(
            f"/reviews/{tid}", headers=ADMIN, json={"approve": True, "reviewer": "maya"}
        )
        assert decided.json()["status"] == "refunded"
        assert stripe_api.routes[1].call_count == 1

        again = c.post(f"/reviews/{tid}", headers=ADMIN, json={"approve": True, "reviewer": "x"})
        assert again.status_code == 409
        assert stripe_api.routes[1].call_count == 1

        stats = c.get("/stats", headers=ADMIN).json()
    assert stats == {
        "by_status": {"refunded": {"count": 1, "amount_cents": 505_000}},
        "automation_rate": 0.0,
        "total_refunded_cents": 505_000,
        "currency": "inr",
        "top_rules": [{"rule": "over_limit", "count": 1}],
    }


def test_review_rejects_bad_bodies(env: dict[str, str]) -> None:
    tid = "00000000-0000-0000-0000-000000000000"
    with app_with(FakeLLM()) as c:
        for body in [{"approve": True}, {"approve": True, "reviewer": "m", "amount": -1}]:
            assert c.post(f"/reviews/{tid}", headers=ADMIN, json=body).status_code == 422


def test_review_of_unknown_case(env: dict[str, str], api_repo: FakeRepo) -> None:
    tid = "00000000-0000-0000-0000-000000000000"
    with app_with(FakeLLM()) as c:
        body = {"approve": True, "reviewer": "m"}
        assert c.post(f"/reviews/{tid}", headers=ADMIN, json=body).status_code == 404
        assert c.get(f"/reviews/{tid}", headers=ADMIN).status_code == 404


def test_review_already_being_decided(env: dict[str, str], api_repo: FakeRepo) -> None:
    with app_with(FakeLLM(parses=[parsed()]), price=500_000) as c:
        tid = ask(c).json()["thread_id"]
        api_repo.locked.add(tid)
        body = {"approve": True, "reviewer": "m"}
        assert c.post(f"/reviews/{tid}", headers=ADMIN, json=body).status_code == 409


def test_bad_cursor_is_400(env: dict[str, str], api_repo: FakeRepo) -> None:
    with app_with(FakeLLM()) as c:
        assert c.get("/refunds?cursor=%%%", headers=ADMIN).status_code == 400
        assert c.get("/reviews?status=done", headers=ADMIN).status_code == 422


def test_customer_sees_a_refund_that_failed_after_the_run(
    env: dict[str, str], api_repo: FakeRepo, stripe_api: respx.Router
) -> None:
    with app_with(FakeLLM(parses=[parsed()])) as c:
        tid = ask(c).json()["thread_id"]
        api_repo.refunds["1004"] = replace(api_repo.refunds["1004"], status="failed")
        body = c.get(f"/refund-requests/{tid}").json()
        case = c.get(f"/reviews/{tid}", headers=ADMIN).json()
    assert (body["status"], "amount" in body) == ("failed", False)
    assert "could not complete" in body["message"]
    assert case["status"] == "failed"


def test_history_filters_by_status(env: dict[str, str], api_repo: FakeRepo) -> None:
    api_repo.refunds["1"] = RefundRow("1", EMAIL, 100, "refunded", "t1")
    api_repo.refunds["2"] = RefundRow("2", EMAIL, 100, "rejected", "t2")
    with app_with(FakeLLM()) as c:
        rejected = c.get("/refunds?status=rejected", headers=ADMIN).json()["items"]
        assert c.get("/refunds?status=bogus", headers=ADMIN).status_code == 422
    assert [row["order_id"] for row in rejected] == ["2"]


def test_cors_allows_only_the_web_origin(env: dict[str, str]) -> None:
    def preflight(c: TestClient, origin: str) -> Any:
        headers = {
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-admin-key",
        }
        return c.options("/reviews/x", headers=headers)

    with app_with(FakeLLM()) as c:
        ok = preflight(c, "http://localhost:5173")
        bad = preflight(c, "https://evil.example")
    assert ok.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert bad.status_code == 400
    assert "access-control-allow-origin" not in bad.headers
