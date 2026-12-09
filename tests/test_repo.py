"""Repo SQL against a real Postgres (the local Docker one), in a throwaway schema.

Skipped when no database is reachable, so `pytest -q` still runs offline.
"""

import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import psycopg
import pytest
from psycopg import AsyncConnection, sql

from db import repo

DB_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://refund:refund@localhost:5432/refund")


@pytest.fixture
async def conn() -> AsyncIterator[AsyncConnection[Any]]:
    try:
        c = await AsyncConnection.connect(DB_URL, connect_timeout=2, autocommit=True)
    except psycopg.OperationalError:
        pytest.skip("no Postgres reachable for repo tests")
    schema = sql.Identifier(f"test_{uuid.uuid4().hex[:12]}")
    await c.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
    await c.execute(sql.SQL("SET search_path TO {}").format(schema))
    await repo.apply_schema(c)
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


async def test_save_refund_never_overwrites_money_that_moved(conn: AsyncConnection[Any]) -> None:
    assert await repo.save_refund(conn, refund("2001", "pending_review"))
    assert await repo.save_refund(conn, refund("2001", "refunding"))
    assert not await repo.save_refund(conn, refund("2001", "rejected"))
    await repo.finish_refund(conn, "2001", "refunded", "re_9")
    assert not await repo.save_refund(conn, refund("2001", "refunding"))
    cur = await conn.execute("SELECT status, stripe_refund_id FROM refunds WHERE order_id = '2001'")
    assert await cur.fetchone() == ("refunded", "re_9")


async def test_failed_refund_can_be_retried(conn: AsyncConnection[Any]) -> None:
    assert await repo.save_refund(conn, refund("2002", "refunding"))
    await repo.finish_refund(conn, "2002", "failed")
    assert await repo.save_refund(conn, refund("2002", "refunding"))


async def test_append_audit_stores_json_payload(conn: AsyncConnection[Any]) -> None:
    await repo.append_audit(conn, "t-1", "policy", {"rule": "over_limit", "amount": 5}, "2003")
    cur = await conn.execute(
        "SELECT order_id, node, payload FROM audit_log WHERE thread_id = 't-1'"
    )
    assert await cur.fetchone() == ("2003", "policy", {"rule": "over_limit", "amount": 5})


async def test_pending_review_belongs_to_its_thread(conn: AsyncConnection[Any]) -> None:
    paused = refund("2004", "pending_review")
    assert await repo.save_refund(conn, paused)
    intruder = repo.RefundRow("2004", "x@evil.com", 0, "rejected", "t-other")
    assert not await repo.save_refund(conn, intruder)
    assert await repo.save_refund(conn, refund("2004", "refunding"))  # same thread resumes


async def test_pending_and_history_pages_use_keyset_cursors(conn: AsyncConnection[Any]) -> None:
    for n in range(5):
        await repo.upsert_refund(conn, refund(f"30{n}", "pending_review"))
    await repo.upsert_refund(conn, refund("399", "refunded"))
    first = await repo.list_pending(conn, 2)
    rest = await repo.list_pending(conn, 10, (first[-1]["created_at"], first[-1]["order_id"]))
    assert [r["order_id"] for r in first + rest] == ["300", "301", "302", "303", "304"]
    newest = await repo.list_refunds(conn, 2)
    older = await repo.list_refunds(conn, 10, (newest[-1]["created_at"], newest[-1]["order_id"]))
    assert len(newest + older) == 6
    assert len({r["order_id"] for r in newest + older}) == 6


async def test_refund_stats(conn: AsyncConnection[Any]) -> None:
    await repo.upsert_refund(conn, refund("401", "refunded", 1_000))
    await repo.upsert_refund(conn, refund("402", "refunded", 2_000))
    await repo.upsert_refund(
        conn,
        repo.RefundRow("403", "a@b.co", 0, "rejected", "t-403", reviewed_by="maya"),
    )
    stats = {row["status"]: row for row in await repo.refund_stats(conn)}
    assert (stats["refunded"]["count"], stats["refunded"]["amount_cents"]) == (2, 3_000)
    assert (stats["rejected"]["count"], stats["rejected"]["automated"]) == (1, 0)


async def test_advisory_lock_is_exclusive_per_thread(conn: AsyncConnection[Any]) -> None:
    other = await AsyncConnection.connect(DB_URL, autocommit=True)
    try:
        async with conn.transaction():
            assert await repo.try_lock_thread(conn, "t-lock")
            async with other.transaction():
                assert not await repo.try_lock_thread(other, "t-lock")
                assert await repo.try_lock_thread(other, "t-free")
    finally:
        await other.close()


async def test_reconcile_refund_by_id_or_stuck_order(conn: AsyncConnection[Any]) -> None:
    await repo.upsert_refund(conn, refund("501", "refunded"))
    await repo.finish_refund(conn, "501", "refunded", "re_501")
    assert await repo.reconcile_refund(conn, "re_501", None, "failed", True) == ("501", "t-501")
    assert await repo.reconcile_refund(conn, "re_501", None, "refunded", False) is None  # stale
    await repo.save_refund(conn, refund("502", "refunding"))
    assert await repo.reconcile_refund(conn, "re_502", "502", "refunded", False) == ("502", "t-502")
    assert await repo.reconcile_refund(conn, "re_other", "503", "refunded", True) is None
    assert await repo.refund_status(conn, "501", "t-501") == "failed"
    assert await repo.refund_status(conn, "501", "t-other") is None
    cur = await conn.execute("SELECT status, stripe_refund_id FROM refunds ORDER BY order_id")
    assert await cur.fetchall() == [("failed", "re_501"), ("refunded", "re_502")]


async def test_history_by_status_pages(conn: AsyncConnection[Any]) -> None:
    for n in range(3):
        await repo.upsert_refund(conn, refund(f"60{n}", "rejected"))
    await repo.upsert_refund(conn, refund("699", "refunded"))
    first = await repo.list_refunds(conn, 2, status="rejected")
    cursor = (first[-1]["created_at"], first[-1]["order_id"])
    rest = await repo.list_refunds(conn, 10, cursor, "rejected")
    assert sorted(r["order_id"] for r in first + rest) == ["600", "601", "602"]
    await conn.execute("UPDATE refunds SET decision_rule = 'damaged' WHERE status = 'rejected'")
    assert await repo.top_rules(conn) == [{"rule": "damaged", "count": 3}]
