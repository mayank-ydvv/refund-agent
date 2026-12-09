"""FastAPI app: customer refund requests, the admin review queue, history and stats."""

import base64
import binascii
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agent import log
from agent.graph import load_ticket, public_view, resume_ticket, start_ticket
from agent.policy import Cents, Order
from agent.state import State
from api import webhooks
from api.cors import SettingsCORS
from api.deps import (
    DB_TIMEOUT_S,
    RateLimiter,
    Runtime,
    RuntimeFactory,
    get_runtime,
    open_runtime,
    rate_limited,
    require_admin,
)
from db import repo
from db.repo import RefundStatus
from settings import Settings

PAGE_MAX = 100
REFUND_FAILED_TEXT = (
    "We tried to refund you, but the payment provider could not complete it. "
    "Our team has been alerted and will contact you shortly."
)
RuntimeDep = Annotated[Runtime, Depends(get_runtime)]
Admin = [Depends(require_admin)]


class RefundRequestIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=2000)
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    approve: bool
    amount: Cents | None = None
    reviewer: str = Field(min_length=1, max_length=100)


def encode_cursor(row: dict[str, Any]) -> str:
    raw = f"{row['created_at'].isoformat()}|{row['order_id']}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def decode_cursor(cursor: str | None) -> repo.Cursor | None:
    if cursor is None:
        return None
    try:
        at, order_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        return datetime.fromisoformat(at), order_id
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc


def page(rows: list[dict[str, Any]], limit: int) -> dict[str, Any]:
    return {
        "items": rows,
        "next_cursor": encode_cursor(rows[-1]) if len(rows) == limit else None,
    }


def order_summary(order: dict[str, Any]) -> dict[str, Any]:
    parsed = Order.model_validate(order)
    return {
        "order_id": parsed.order_id,
        "email": parsed.email,
        "financial_status": parsed.financial_status,
        "delivered_at": parsed.delivered_at,
        "line_items": [item.model_dump() for item in parsed.line_items],
        "shipping": parsed.shipping,
        "total": parsed.total,
    }


async def with_refund_status(rt: Runtime, view: dict[str, Any], state: State) -> dict[str, Any]:
    """The run ends at `refunded`; a later Stripe webhook may have failed the refund."""
    order_id = state.get("order_id")
    if view["status"] != "refunded" or not order_id:
        return view
    async with rt.pool.connection() as conn:
        status = await repo.refund_status(conn, order_id, view["thread_id"])
    if status != "failed":
        return view
    return {"thread_id": view["thread_id"], "status": "failed", "message": REFUND_FAILED_TEXT}


def create_app(runtime_factory: RuntimeFactory = open_runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        log.configure()
        settings = Settings()  # refuses non-test Stripe keys before anything starts
        app.state.settings = settings
        app.state.rate_limiter = RateLimiter()
        async with runtime_factory(settings) as runtime:
            app.state.runtime = runtime
            yield

    app = FastAPI(title="Refund Agent", lifespan=lifespan)
    app.add_middleware(SettingsCORS)
    app.include_router(webhooks.router)

    @app.get("/health")
    async def health(rt: RuntimeDep) -> JSONResponse:
        try:
            async with rt.pool.connection(timeout=DB_TIMEOUT_S) as conn:
                await conn.execute("SELECT 1")
        except Exception:
            return JSONResponse({"status": "error", "db": "down", "config": "ok"}, status_code=503)
        return JSONResponse({"status": "ok", "db": "ok", "config": "ok"})

    @app.post("/refund-requests", dependencies=[Depends(rate_limited)])
    async def create_refund_request(body: RefundRequestIn, rt: RuntimeDep) -> dict[str, Any]:
        return await start_ticket(rt.graph, body.text, body.email)

    @app.get("/refund-requests/{thread_id}")
    async def get_refund_request(thread_id: UUID, rt: RuntimeDep) -> dict[str, Any]:
        ticket = await load_ticket(rt.graph, str(thread_id))
        if ticket is None:
            raise HTTPException(status_code=404, detail="unknown request")
        return await with_refund_status(rt, public_view(str(thread_id), *ticket), ticket[0])

    @app.get("/reviews", dependencies=Admin)
    async def list_reviews(
        rt: RuntimeDep,
        status: Literal["pending"] = "pending",
        limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        async with rt.pool.connection() as conn:
            rows = await repo.list_pending(conn, limit, decode_cursor(cursor))
        return page(rows, limit)

    @app.get("/reviews/{thread_id}", dependencies=Admin)
    async def get_review(thread_id: UUID, rt: RuntimeDep) -> dict[str, Any]:
        ticket = await load_ticket(rt.graph, str(thread_id))
        if ticket is None:
            raise HTTPException(status_code=404, detail="unknown case")
        state, pending = ticket
        view = await with_refund_status(rt, public_view(str(thread_id), state, pending), state)
        async with rt.pool.connection() as conn:
            trail = await repo.audit_trail(conn, str(thread_id))
        return {
            **view,
            "pending": pending,
            "email": state.get("email"),
            "text": state.get("text"),
            "reason": state.get("reason"),
            "rule": state.get("rule"),
            "amount": state.get("amount"),
            "eligible": state.get("eligible"),
            "history_30d": state.get("history_30d"),
            "prior_refunded": state.get("prior_refunded"),
            "reviewed_by": state.get("reviewed_by"),
            "error": state.get("error"),
            "order": order_summary(state["order"]) if state.get("order") else None,
            "audit": trail,
        }

    @app.post("/reviews/{thread_id}", dependencies=Admin)
    async def decide_review(thread_id: UUID, body: ReviewIn, rt: RuntimeDep) -> dict[str, Any]:
        tid = str(thread_id)
        async with rt.pool.connection() as conn, conn.transaction():
            if not await repo.try_lock_thread(conn, tid):
                raise HTTPException(status_code=409, detail="case is being decided")
            ticket = await load_ticket(rt.graph, tid)
            if ticket is None:
                raise HTTPException(status_code=404, detail="unknown case")
            if not ticket[1]:
                raise HTTPException(status_code=409, detail="case is not pending review")
            verdict = {"approve": body.approve, "amount": body.amount, "by": body.reviewer}
            return await resume_ticket(rt.graph, tid, verdict)

    @app.get("/refunds", dependencies=Admin)
    async def list_refunds(
        rt: RuntimeDep,
        limit: Annotated[int, Query(ge=1, le=PAGE_MAX)] = 20,
        cursor: str | None = None,
        status: RefundStatus | None = None,
    ) -> dict[str, Any]:
        async with rt.pool.connection() as conn:
            rows = await repo.list_refunds(conn, limit, decode_cursor(cursor), status)
        return page(rows, limit)

    @app.get("/stats", dependencies=Admin)
    async def stats(rt: RuntimeDep) -> dict[str, Any]:
        async with rt.pool.connection() as conn:
            rows = await repo.refund_stats(conn)
            rules = await repo.top_rules(conn)
        by_status = {
            row["status"]: {"count": row["count"], "amount_cents": int(row["amount_cents"])}
            for row in rows
        }
        decided = [row for row in rows if row["status"] in ("refunded", "rejected")]
        decided_count = sum(row["count"] for row in decided)
        automated = sum(row["automated"] for row in decided)
        refunded = next((row["amount_cents"] for row in rows if row["status"] == "refunded"), 0)
        return {
            "by_status": by_status,
            "automation_rate": round(automated / decided_count, 4) if decided_count else None,
            "total_refunded_cents": int(refunded),
            "currency": app.state.settings.currency,
            "top_rules": rules,
        }

    return app


app = create_app()
