"""Repo SQL against a real Postgres (the local Docker one), in a throwaway schema.

Skipped when no database is reachable, so `pytest -q` still runs offline.
"""

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import AsyncConnection, sql

from db import repo

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://refund:refund@localhost:5432/refund")
SCHEMA_SQL = (Path(__file__).resolve().parent.parent / "db" / "schema.sql").read_text()


@pytest.fixture
async def conn() -> AsyncIterator[AsyncConnection[Any]]:
    try:
        c = await AsyncConnection.connect(DB_URL, connect_timeout=2, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("no Postgres reachable for repo tests")
    schema = sql.Identifier(f"test_{uuid.uuid4().hex[:12]}")
    await c.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    await c.execute(sql.SQL("SET search_path TO {}").format(schema))
    await c.execute(SCHEMA_SQL)  # trusted local file
    try:
        yield c
    finally:
        await c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
        await c.close()


def refund(order_id: str, status: repo.RefundStatus, amount: int = 10_000) -> repo.RefundRow:
    return repo.RefundRow(
        order_id=order_id,
        customer_email="Repeat@Example.com ",
        amount_cents=amount,
        status=status,
        thread_id=f"t-{order_id}",
    )


async def test_policy_config_loads_schema_defaults(conn: AsyncConnection[Any]) -> None:
    cfg = await repo.load_policy_config(conn)
    assert cfg == {
        "auto_refund_enabled": True,
        "auto_limit_cents": 200_000,
        "window_days": 30,
        "max_refunds_30d": 2,
        "non_refundable_types": ["gift_card", "final_sale", "perishable"],
    }


async def test_order_payment_upsert_and_lookup(conn: AsyncConnection[Any]) -> None:
    assert await repo.get_payment_intent(conn, "1043") is None
    await repo.upsert_order_payment(conn, "1043", "pi_1")
    await repo.upsert_order_payment(conn, "1043", "pi_2")
    assert await repo.get_payment_intent(conn, "1043") == "pi_2"


async def test_recent_refunds_count_only_money_moved_and_normalize_email(
    conn: AsyncConnection[Any],
) -> None:
    for order_id, status in [("1", "refunded"), ("2", "refunding"), ("3", "rejected")]:
        await repo.upsert_refund(conn, refund(order_id, status))  # type: ignore[arg-type]
    await conn.execute(
        "UPDATE refunds SET created_at = now() - interval '31 days' WHERE order_id = '2'"
    )
    assert await repo.count_recent_refunds(conn, "repeat@example.com") == 1
    assert await repo.count_recent_refunds(conn, "REPEAT@example.com", days=60) == 2
    assert await repo.count_recent_refunds(conn, "nobody@example.com") == 0


async def test_refunded_amount_and_upsert_keeps_stripe_id(conn: AsyncConnection[Any]) -> None:
    assert await repo.refunded_amount(conn, "9") == 0
    await repo.upsert_refund(conn, refund("9", "pending_review"))
    assert await repo.refunded_amount(conn, "9") == 0
    done = repo.RefundRow(**{**refund("9", "refunded").__dict__, "stripe_refund_id": "re_1"})
    await repo.upsert_refund(conn, done)
    await repo.upsert_refund(conn, refund("9", "refunded", amount=7_000))
    cur = await conn.execute(
        "SELECT amount_cents, stripe_refund_id FROM refunds WHERE order_id='9'"
    )
    assert await cur.fetchone() == (7_000, "re_1")
    assert await repo.refunded_amount(conn, "9") == 7_000
