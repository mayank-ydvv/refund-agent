"""In-memory stand-ins for the DB, Shopify and the LLM, so node and graph tests run offline.

Stripe is not faked here: tests mock its HTTP API with respx, like test_stripe_client.py.
"""

from collections import Counter
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import stripe
from psycopg_pool import AsyncConnectionPool

from agent.llm import LLMError, ParsedRequest, Usage
from agent.nodes import Deps
from agent.policy import LineItem, Order
from agent.tools import stripe_client
from agent.tools.shopify import OrderNotFound, ShopifyClient
from db import repo

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
EMAIL = "asha@example.com"
PI = "pi_test_1004"
CONFIG = {
    "auto_refund_enabled": True,
    "auto_limit_cents": 200_000,
    "window_days": 30,
    "max_refunds_30d": 2,
    "non_refundable_types": ["gift_card", "final_sale", "perishable"],
}


def make_order(order_id: str = "1004", price: int = 69_900, **overrides: Any) -> Order:
    fields: dict[str, Any] = {
        "order_id": order_id,
        "email": EMAIL,
        "financial_status": "paid",
        "delivered_at": NOW - timedelta(days=5),
        "line_items": (LineItem(product_type="home", price=price, quantity=1),),
        "shipping": 5_000,
        **overrides,
    }
    return Order(**fields)


def parsed(
    order_number: str | None = "1004", reason: Any = "damaged", amount: str | None = None
) -> ParsedRequest:
    return ParsedRequest(order_number=order_number, reason=reason, requested_amount=amount)


class FakePool:
    @asynccontextmanager
    async def connection(self) -> AsyncIterator[None]:
        yield None


@dataclass
class FakeRepo:
    """Mirrors the db.repo functions the nodes call, including save_refund's guard."""

    payments: dict[str, str] = field(default_factory=dict)
    refunds: dict[str, repo.RefundRow] = field(default_factory=dict)
    audit: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=lambda: dict(CONFIG))
    recent: int = 0

    RefundRow = repo.RefundRow

    async def append_audit(
        self, _: None, thread_id: str, node: str, payload: Mapping[str, Any], order_id: Any = None
    ) -> None:
        self.audit.append((thread_id, node, dict(payload)))

    async def get_payment_intent(self, _: None, order_id: str) -> str | None:
        return self.payments.get(order_id)

    async def upsert_order_payment(self, _: None, order_id: str, payment_intent: str) -> None:
        self.payments[order_id] = payment_intent

    async def count_recent_refunds(self, _: None, email: str, days: int = 30) -> int:
        return self.recent

    async def refunded_amount(self, _: None, order_id: str) -> int:
        row = self.refunds.get(order_id)
        return row.amount_cents if row and row.status in repo.MONEY_MOVED else 0

    async def load_policy_config(self, _: None) -> dict[str, Any]:
        return dict(self.config)

    async def save_refund(self, _: None, row: repo.RefundRow) -> bool:
        current = self.refunds.get(row.order_id)
        if current and (
            current.status in repo.MONEY_MOVED
            or (current.status == "pending_review" and current.thread_id != row.thread_id)
        ):
            return False
        self.refunds[row.order_id] = row
        return True

    async def finish_refund(
        self, _: None, order_id: str, status: Any, stripe_refund_id: str | None = None
    ) -> None:
        row = self.refunds[order_id]
        self.refunds[order_id] = replace(
            row, status=status, stripe_refund_id=stripe_refund_id or row.stripe_refund_id
        )

    locked: set[str] = field(default_factory=set)

    async def try_lock_thread(self, _: Any, thread_id: str) -> bool:
        return thread_id not in self.locked

    def _as_dict(self, row: repo.RefundRow) -> dict[str, Any]:
        return {**row.__dict__, "created_at": NOW, "updated_at": NOW}

    async def list_pending(self, _: Any, limit: int, after: Any = None) -> list[dict[str, Any]]:
        rows = [r for r in self.refunds.values() if r.status == "pending_review"]
        return [self._as_dict(r) for r in rows][:limit]

    async def list_refunds(
        self, _: Any, limit: int, before: Any = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        rows = [r for r in self.refunds.values() if status in (None, r.status)]
        return [self._as_dict(r) for r in rows][:limit]

    async def top_rules(self, _: Any, limit: int = 5) -> list[dict[str, Any]]:
        counts = Counter(r.decision_rule for r in self.refunds.values() if r.decision_rule)
        return [{"rule": rule, "count": n} for rule, n in counts.most_common(limit)]

    async def refund_stats(self, _: Any) -> list[dict[str, Any]]:
        stats: dict[str, dict[str, Any]] = {}
        for r in self.refunds.values():
            s = stats.setdefault(
                r.status, {"status": r.status, "count": 0, "automated": 0, "amount_cents": 0}
            )
            s["count"] += 1
            s["automated"] += r.reviewed_by is None
            s["amount_cents"] += r.amount_cents
        return list(stats.values())

    async def audit_trail(self, _: Any, thread_id: str) -> list[dict[str, Any]]:
        return [
            {"node": node, "payload": payload, "ts": NOW}
            for tid, node, payload in self.audit
            if tid == thread_id
        ]

    async def reconcile_refund(
        self, _: Any, stripe_refund_id: str, order_id: str | None, status: Any, settled: bool
    ) -> tuple[str, str] | None:
        for key, row in self.refunds.items():
            matches = row.stripe_refund_id == stripe_refund_id or (
                key == order_id and row.stripe_refund_id is None and row.status == "refunding"
            )
            if matches and (row.status != "failed" or settled):
                self.refunds[key] = replace(row, status=status, stripe_refund_id=stripe_refund_id)
                return key, row.thread_id
        return None

    async def refund_status(self, _: Any, order_id: str, thread_id: str) -> str | None:
        row = self.refunds.get(order_id)
        return row.status if row and row.thread_id == thread_id else None

    def nodes_run(self) -> list[str]:
        return [node for _, node, _ in self.audit]


@dataclass
class FakeShopify:
    orders: dict[str, Order] = field(default_factory=dict)
    error: Exception | None = None
    references: dict[str, str] = field(default_factory=dict)  # order -> pi_ noted on the order
    reference_error: Exception | None = None

    async def payment_reference(self, number: str) -> str | None:
        if self.reference_error:
            raise self.reference_error
        return self.references.get(number)

    async def get_order(self, number: str) -> Order:
        if self.error:
            raise self.error
        if number not in self.orders:
            raise OrderNotFound(number)
        return self.orders[number]


@dataclass
class FakeLLM:
    """`extract` pops scripted results (an exception is raised); `write` echoes the facts."""

    parses: list[ParsedRequest | Exception] = field(default_factory=list)
    write_error: bool = False
    extract_inputs: list[str] = field(default_factory=list)
    write_inputs: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)

    async def extract(self, system: str, text: str) -> ParsedRequest:
        self.extract_inputs.append(text)
        result = self.parses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def write(self, system: str, prompt: str) -> str:
        self.write_inputs.append(prompt)
        if self.write_error:
            raise LLMError("down")
        return f"LLM reply for: {prompt}"

    async def aclose(self) -> None:
        return None


def stripe_for_respx() -> stripe.StripeClient:
    """Stripe prefers httpx2 when installed (anthropic pulls it in); respx patches httpx only.

    `_lib` is Stripe's own hook for its unit tests; production uses the default.
    """
    http = stripe.HTTPXClient(timeout=stripe_client.TIMEOUT_S, _lib=httpx)
    return stripe_client.make_client("sk_test_x", http)


def make_deps(shopify: FakeShopify, llm: FakeLLM) -> Deps:
    return Deps(
        pool=cast(AsyncConnectionPool[Any], FakePool()),
        shopify=cast(ShopifyClient, shopify),
        stripe=stripe_for_respx(),
        llm=llm,
        currency="inr",
        now=lambda: NOW,
    )
