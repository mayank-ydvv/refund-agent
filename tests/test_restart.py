"""Phase 4 done-criterion against the real local Postgres (skipped when it isn't running):
a high-value ticket pauses, the API restarts, and the case refunds after an approve.

Real: Postgres, repo SQL, the Postgres checkpointer. Faked: Shopify and the LLM.
Stripe: respx.
"""

import os
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
import respx
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from agent.nodes import Deps
from api.deps import open_runtime
from api.main import create_app
from settings import Settings
from tests.fakes import EMAIL, NOW, PI, FakeLLM, FakeShopify, make_order, parsed, stripe_for_respx

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://refund:refund@localhost:5432/refund")
REFUNDS_URL = "https://api.stripe.com/v1/refunds"
ADMIN = {"X-Admin-Key": "admin-secret"}


@pytest.fixture
def schema_url(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A throwaway schema; DATABASE_URL points every pool at it via search_path."""
    try:
        conn = psycopg.connect(DB_URL, connect_timeout=2, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("no Postgres reachable")
    name = f"test_{uuid.uuid4().hex[:12]}"
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    url = f"{DB_URL}?options={quote(f'-csearch_path={name}')}"
    monkeypatch.setenv("DATABASE_URL", url)
    try:
        yield url
    finally:
        conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))
        conn.close()


@asynccontextmanager
async def fake_clients(
    llm: FakeLLM, settings: Settings, pool: AsyncConnectionPool[Any]
) -> AsyncIterator[Deps]:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO order_payments VALUES ('1004', %s) ON CONFLICT DO NOTHING", (PI,)
        )
    yield Deps(
        pool=pool,
        shopify=FakeShopify(orders={"1004": make_order(price=500_000)}),  # type: ignore[arg-type]
        stripe=stripe_for_respx(),
        llm=llm,
        currency="inr",
        now=lambda: NOW,
    )


def api(llm: FakeLLM) -> TestClient:
    def runtime(settings: Settings) -> Any:
        return open_runtime(settings, partial(fake_clients, llm))

    return TestClient(create_app(runtime))


def test_paused_case_survives_restart_and_refunds_on_approve(schema_url: str) -> None:
    with respx.mock as stripe_api:
        stripe_api.get(REFUNDS_URL).respond(json={"object": "list", "data": [], "has_more": False})
        create = stripe_api.post(REFUNDS_URL).respond(
            json={"id": "re_9", "object": "refund", "amount": 505_000, "status": "succeeded"}
        )
        with api(FakeLLM(parses=[parsed()])) as first:
            paused = first.post("/refund-requests", json={"text": "#1004 broke", "email": EMAIL})
        tid = paused.json()["thread_id"]
        assert paused.json()["status"] == "pending_review"

        with api(FakeLLM()) as second:  # a brand-new process: only Postgres remembers the case
            assert second.get(f"/refund-requests/{tid}").json()["status"] == "pending_review"
            queue = second.get("/reviews", headers=ADMIN).json()["items"]
            assert [item["thread_id"] for item in queue] == [tid]
            decided = second.post(
                f"/reviews/{tid}", headers=ADMIN, json={"approve": True, "reviewer": "maya"}
            )
            assert decided.json()["status"] == "refunded"
            history = second.get("/refunds", headers=ADMIN).json()["items"]

        assert create.call_count == 1
        assert create.calls[0].request.headers["Idempotency-Key"] == "refund-1004"
    assert [(r["status"], r["reviewed_by"], r["stripe_refund_id"]) for r in history] == [
        ("refunded", "maya", "re_9")
    ]
