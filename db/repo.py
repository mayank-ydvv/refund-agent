"""All SQL lives here. Every query is a primary-key or indexed lookup."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

RefundStatus = Literal["pending_review", "refunding", "refunded", "rejected", "failed"]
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
    status: Literal["refunded", "failed"],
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
