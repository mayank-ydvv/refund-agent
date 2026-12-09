"""Builds the refund StateGraph and runs tickets through it."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, GraphOutput
from psycopg_pool import AsyncConnectionPool

from agent.llm import make_llm
from agent.nodes import Deps, Nodes
from agent.state import State
from agent.tools import stripe_client
from agent.tools.shopify import make_shopify
from settings import Settings

Status = Literal["refunded", "pending_review", "rejected", "error"]
Graph = CompiledStateGraph[State, None, State, State]


def after(next_node: str) -> Any:
    """Edge to `next_node`, or straight to notify if the node set an error."""

    def route(state: State) -> str:
        return "notify" if state.get("error") else next_node

    return route


def by_decision(state: State) -> str:
    if state.get("error"):
        return "notify"
    return {"refund": "refund", "review": "human_review"}.get(state.get("decision", ""), "notify")


def build_graph(nodes: Nodes, checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    g = StateGraph(State)
    g.add_node("parse", nodes.parse)
    g.add_node("fetch_order", nodes.fetch_order)
    g.add_node("verify", nodes.verify)
    g.add_node("policy", nodes.policy)
    g.add_node("human_review", nodes.human_review)
    g.add_node("refund", nodes.refund)
    g.add_node("notify", nodes.notify)

    g.add_edge(START, "parse")
    g.add_conditional_edges("parse", after("fetch_order"), ["fetch_order", "notify"])
    g.add_conditional_edges("fetch_order", after("verify"), ["verify", "notify"])
    g.add_conditional_edges("verify", after("policy"), ["policy", "notify"])
    g.add_conditional_edges("policy", by_decision, ["refund", "human_review", "notify"])
    g.add_conditional_edges("human_review", by_decision, ["refund", "notify"])
    g.add_edge("refund", "notify")
    g.add_edge("notify", END)
    return g.compile(checkpointer=checkpointer)


def status_of(state: State, interrupted: bool) -> Status:
    if interrupted:
        return "pending_review"
    if state.get("error"):
        return "error"
    return "refunded" if state.get("decision") == "refund" else "rejected"


def public_view(thread_id: str, state: State, interrupted: bool) -> dict[str, Any]:
    """What a customer may see about a run: never the full state."""
    status = status_of(state, interrupted)
    body: dict[str, Any] = {
        "thread_id": thread_id,
        "status": status,
        "message": state.get("message", ""),
    }
    if status in ("refunded", "pending_review"):
        body["amount"] = state.get("amount")
    return body


def outcome(thread_id: str, result: GraphOutput[State]) -> dict[str, Any]:
    return public_view(thread_id, result.value, bool(result.interrupts))


async def load_ticket(graph: Graph, thread_id: str) -> tuple[State, bool] | None:
    """(state, waiting_for_review) from the checkpointer, or None for an unknown thread."""
    snap = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    if not snap.values:
        return None
    return cast(State, snap.values), bool(snap.interrupts)


async def start_ticket(graph: Graph, text: str, email: str) -> dict[str, Any]:
    thread_id = str(uuid.uuid4())
    state: State = {"thread_id": thread_id, "text": text, "email": email}
    result = await graph.ainvoke(state, {"configurable": {"thread_id": thread_id}}, version="v2")
    return outcome(thread_id, result)


async def resume_ticket(graph: Graph, thread_id: str, verdict: dict[str, Any]) -> dict[str, Any]:
    result = await graph.ainvoke(
        Command(resume=verdict), {"configurable": {"thread_id": thread_id}}, version="v2"
    )
    return outcome(thread_id, result)


@asynccontextmanager
async def open_deps(settings: Settings, pool: AsyncConnectionPool[Any]) -> AsyncIterator[Deps]:
    """Clients for one process; closed on exit. The pool is owned by the caller."""
    shopify = make_shopify(settings)
    llm = make_llm(settings)
    try:
        yield Deps(
            pool=pool,
            shopify=shopify,
            stripe=stripe_client.make_client(settings.stripe_secret_key.get_secret_value()),
            llm=llm,
            currency=settings.currency.lower(),
        )
    finally:
        await shopify.aclose()
        await llm.aclose()
