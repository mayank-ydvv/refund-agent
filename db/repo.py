"""All SQL lives here. Every query is a primary-key or indexed lookup."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

RefundStatus = Literal["pending_review", "refunding", "refunded", "rejected", "failed"]
FinalStatus = Literal["refunded", "failed"]
MONEY_MOVED = ("refunding", "refunded")
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def normalize_email(email: str) -> str:
    return email.strip().casefold()


@dataclass(frozen=True)
class RefundRow:
    order_id: str
    customer_email: str
    amount_cents: int
    status: RefundStatus
    thread_id: str
    currency: str = "inr"
    reason_category: str | None = None
    decision_rule: str | None = None
    stripe_refund_id: str | None = None
    reviewed_by: str | None = None


async def apply_schema(conn: AsyncConnection[Any]) -> None:
    """Idempotent: CREATE ... IF NOT EXISTS and ON CONFLICT DO NOTHING throughout."""
    await conn.execute(SCHEMA_PATH.read_text())  # trusted local file


async def load_policy_config(conn: AsyncConnection[Any]) -> dict[str, Any]:
    """The whole policy_config table in one query, as {key: decoded JSON value}."""
    cur = await conn.execute("SELECT key, value FROM policy_config")
    return {key: value for key, value in await cur.fetchall()}


async def get_payment_intent(conn: AsyncConnection[Any], order_id: str) -> str | None:
    cur = await conn.execute(
        "SELECT payment_intent FROM order_payments WHERE order_id = %s", (order_id,)
    )
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def upsert_order_payment(
    conn: AsyncConnection[Any], order_id: str, payment_intent: str
) -> None:
    await conn.execute(
        """INSERT INTO order_payments (order_id, payment_intent) VALUES (%s, %s)
           ON CONFLICT (order_id) DO UPDATE SET payment_intent = EXCLUDED.payment_intent""",
        (order_id, payment_intent),
    )


async def count_recent_refunds(conn: AsyncConnection[Any], email: str, days: int = 30) -> int:
    """Refunds that moved money for this customer in the last `days` (index refunds_email_time)."""
    cur = await conn.execute(
        """SELECT count(*) FROM refunds
           WHERE customer_email = %s AND created_at > now() - make_interval(days => %s)
             AND status = ANY(%s)""",
        (normalize_email(email), days, list(MONEY_MOVED)),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


async def refunded_amount(conn: AsyncConnection[Any], order_id: str) -> int:
    """Amount already refunded (or being refunded) for this order according to our DB."""
    cur = await conn.execute(
        "SELECT amount_cents FROM refunds WHERE order_id = %s AND status = ANY(%s)",
        (order_id, list(MONEY_MOVED)),
    )
    row = await cur.fetchone()
    return int(row[0]) if row else 0


_UPSERT_REFUND = """
    INSERT INTO refunds (order_id, customer_email, amount_cents, currency, status,
                         reason_category, decision_rule, stripe_refund_id, thread_id, reviewed_by)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (order_id) DO UPDATE SET
      amount_cents = EXCLUDED.amount_cents, status = EXCLUDED.status,
      reason_category = EXCLUDED.reason_category, decision_rule = EXCLUDED.decision_rule,
      stripe_refund_id = COALESCE(EXCLUDED.stripe_refund_id, refunds.stripe_refund_id),
      thread_id = EXCLUDED.thread_id,
      reviewed_by = COALESCE(EXCLUDED.reviewed_by, refunds.reviewed_by),
      updated_at = now()"""


def _refund_params(row: RefundRow) -> tuple[Any, ...]:
    return (
        row.order_id,
        normalize_email(row.customer_email),
        row.amount_cents,
        row.currency,
        row.status,
        row.reason_category,
        row.decision_rule,
        row.stripe_refund_id,
        row.thread_id,
        row.reviewed_by,
    )


async def upsert_refund(conn: AsyncConnection[Any], row: RefundRow) -> None:
    """Unconditional write (seed data). The agent uses `save_refund` / `finish_refund`."""
    await conn.execute(_UPSERT_REFUND, _refund_params(row))


async def save_refund(conn: AsyncConnection[Any], row: RefundRow) -> bool:
    """Write a decision unless the order is taken: money already moved (refunding/refunded),
    or another run's case is waiting for review.

    Returns False when blocked, so a second ticket can neither repeat a refund nor knock a
    paused case out of the review queue.
    """
    cur = await conn.execute(
        _UPSERT_REFUND
        + """ WHERE refunds.status <> ALL(%s)
                AND NOT (refunds.status = 'pending_review'
                         AND refunds.thread_id <> EXCLUDED.thread_id)
              RETURNING order_id""",
        (*_refund_params(row), list(MONEY_MOVED)),
    )
    return await cur.fetchone() is not None


async def finish_refund(
    conn: AsyncConnection[Any],
    order_id: str,
    status: FinalStatus,
    stripe_refund_id: str | None = None,
) -> None:
    await conn.execute(
        """UPDATE refunds SET status = %s,
             stripe_refund_id = COALESCE(%s, stripe_refund_id), updated_at = now()
           WHERE order_id = %s""",
        (status, stripe_refund_id, order_id),
    )


async def append_audit(
    conn: AsyncConnection[Any],
    thread_id: str,
    node: str,
    payload: Mapping[str, Any],
    order_id: str | None = None,
) -> None:
    await conn.execute(
        "INSERT INTO audit_log (thread_id, order_id, node, payload) VALUES (%s, %s, %s, %s)",
        (thread_id, order_id, node, Jsonb(dict(payload))),
    )


Cursor = tuple[datetime, str]  # (created_at, order_id): keyset pagination, stable under ties
CASE_COLUMNS = """order_id, thread_id, customer_email, amount_cents, currency, status,
                  reason_category, decision_rule, stripe_refund_id, reviewed_by,
                  created_at, updated_at"""


async def try_lock_thread(conn: AsyncConnection[Any], thread_id: str) -> bool:
    """Transaction-scoped advisory lock: one reviewer decision per case at a time."""
    cur = await conn.execute(
        "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (thread_id,)
    )
    row = await cur.fetchone()
    return bool(row and row[0])


async def list_pending(
    conn: AsyncConnection[Any], limit: int, after: Cursor | None = None
) -> list[dict[str, Any]]:
    """Oldest first (index refunds_pending)."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""SELECT {CASE_COLUMNS} FROM refunds
            WHERE status = 'pending_review'
              AND (%(at)s::timestamptz IS NULL OR (created_at, order_id) > (%(at)s, %(id)s))
            ORDER BY created_at, order_id LIMIT %(limit)s""",
        {"at": after[0] if after else None, "id": after[1] if after else None, "limit": limit},
    )
    return await cur.fetchall()


async def list_refunds(
    conn: AsyncConnection[Any],
    limit: int,
    before: Cursor | None = None,
    status: RefundStatus | None = None,
) -> list[dict[str, Any]]:
    """Newest first, optionally one status (indexes refunds_created / refunds_status_created,
    scanned backwards). Conditions are only added when used, so each query shape gets a
    plan that uses its index."""
    where = []
    params: dict[str, Any] = {"limit": limit}
    if status is not None:
        where.append("status = %(status)s")
        params["status"] = status
    if before is not None:
        where.append("(created_at, order_id) < (%(at)s, %(id)s)")
        params.update(at=before[0], id=before[1])
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        f"""SELECT {CASE_COLUMNS} FROM refunds
            {"WHERE " + " AND ".join(where) if where else ""}
            ORDER BY created_at DESC, order_id DESC LIMIT %(limit)s""",
        params,
    )
    return await cur.fetchall()


async def refund_stats(conn: AsyncConnection[Any]) -> list[dict[str, Any]]:
    """Per status: count, cases decided without a reviewer, and money (minor units)."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """SELECT status, count(*) AS count,
                  count(*) FILTER (WHERE reviewed_by IS NULL) AS automated,
                  coalesce(sum(amount_cents), 0) AS amount_cents
           FROM refunds GROUP BY status"""
    )
    return await cur.fetchall()


async def audit_trail(conn: AsyncConnection[Any], thread_id: str) -> list[dict[str, Any]]:
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        "SELECT node, payload, ts FROM audit_log WHERE thread_id = %s ORDER BY ts, id",
        (thread_id,),
    )
    return await cur.fetchall()


async def reconcile_refund(
    conn: AsyncConnection[Any],
    stripe_refund_id: str,
    order_id: str | None,
    status: FinalStatus,
    settled: bool,
) -> tuple[str, str] | None:
    """Apply Stripe's view of a refund. Matches by refund id, or, for a run that stopped
    between the Stripe call and recording its id, by order in `refunding`.
    Events can arrive out of order, so a `failed` row changes only on a settled
    Stripe status (succeeded/failed/canceled), never on a late `pending`.
    Returns (order_id, thread_id) of the updated row, or None if no row matched.
    """
    cur = await conn.execute(
        """UPDATE refunds SET status = %s, stripe_refund_id = %s, updated_at = now()
           WHERE (stripe_refund_id = %s
                  OR (order_id = %s AND stripe_refund_id IS NULL AND status = 'refunding'))
             AND (status <> 'failed' OR %s)
           RETURNING order_id, thread_id""",
        (status, stripe_refund_id, stripe_refund_id, order_id, settled),
    )
    row = await cur.fetchone()
    return None if row is None else (str(row[0]), str(row[1]))


async def refund_status(
    conn: AsyncConnection[Any], order_id: str, thread_id: str
) -> RefundStatus | None:
    """Status of the refunds row this run owns (the webhook may have changed it)."""
    cur = await conn.execute(
        "SELECT status FROM refunds WHERE order_id = %s AND thread_id = %s", (order_id, thread_id)
    )
    row = await cur.fetchone()
    return None if row is None else cast(RefundStatus, row[0])


async def top_rules(conn: AsyncConnection[Any], limit: int = 5) -> list[dict[str, Any]]:
    """Most frequent policy rules behind decisions (an admin page aggregate)."""
    cur = conn.cursor(row_factory=dict_row)
    await cur.execute(
        """SELECT decision_rule AS rule, count(*) AS count FROM refunds
           WHERE decision_rule IS NOT NULL
           GROUP BY decision_rule ORDER BY count DESC, decision_rule LIMIT %s""",
        (limit,),
    )
    return await cur.fetchall()
