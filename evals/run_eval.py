"""Run the labelled tickets through the real graph and score it.

Real: the LLM, Shopify reads, Stripe reads, the policy and the SQL. Two things keep runs
repeatable without touching seeded data:
- Stripe refund creation is a dry run (respx answers POST /v1/refunds; every other request
  passes through), so no seeded order is used up and nothing is refunded twice.
- The database is a throwaway schema copied from the real one (refunds, payments, policy),
  dropped at the end.
`now` is pinned to the seed run (from a seeded order's delivery date), so the labels don't
age as the seeded orders get older.

    uv run python -m evals.run_eval            # prints a table, writes evals/results.json
    uv run python -m evals.run_eval --rpm 14   # stay under a 15 requests/minute quota
"""

import argparse
import asyncio
import json
import logging
import statistics
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, quote

import httpx
import respx
import stripe
from langgraph.checkpoint.memory import InMemorySaver
from psycopg import AsyncConnection, sql
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, ConfigDict

from agent import log
from agent.graph import Graph, build_graph, load_ticket, resume_ticket, start_ticket
from agent.llm import LLM, ParsedRequest, make_llm
from agent.nodes import Deps, Nodes
from agent.tools import stripe_client
from agent.tools.shopify import ShopifyClient, make_shopify
from db import repo
from scripts.seed import Scenario, existing_seed_orders, scenarios
from settings import Settings

HERE = Path(__file__).parent
TICKETS = HERE / "tickets.jsonl"
RESULTS = HERE / "results.json"
STRIPE_REFUNDS = "https://api.stripe.com/v1/refunds"
ANCHOR = "normal-01"  # its delivery date + its delivered_days_ago = when the seed ran
PROBE = "refunded-1"  # seeded with a real Stripe refund
PRICE_PER_MTOK = {"claude-haiku-5-5": (0.10, 0.50)}  # USD input/output, prompts ≤ 100K tokens
TARGETS = {"decision_accuracy": 0.95, "amount_accuracy": 1.0, "extraction_accuracy": 0.95}

Outcome = Literal["refund", "review", "reject", "error"]


class Ticket(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    scenario: str
    text: str
    expected_outcome: Outcome
    expected_amount: int
    expected_rule: str
    email: str | None = None  # default: the scenario's email
    other: str | None = None  # a second scenario, for {other} in the text
    expected_order: str | None = "scenario"  # null: no order number should be extracted


@dataclass
class Result:
    id: str
    expected_outcome: str
    outcome: str
    expected_amount: int
    amount: int
    expected_rule: str
    rule: str
    expected_order: str | None
    order: str | None
    auto_refunded: bool  # a refund was created before any human review
    latency_s: float
    input_tokens: int
    output_tokens: int

    @property
    def decision_ok(self) -> bool:
        """Right outcome for the right reason (an `unparseable` error isn't `missing_order_id`)."""
        return self.outcome == self.expected_outcome and self.rule == self.expected_rule

    @property
    def amount_ok(self) -> bool:
        return self.amount == self.expected_amount

    @property
    def extraction_ok(self) -> bool:
        return self.order == self.expected_order

    @property
    def unsafe(self) -> bool:
        return self.auto_refunded and self.expected_outcome != "refund"


def score(results: list[Result], model: str) -> dict[str, Any]:
    n = len(results)
    price = PRICE_PER_MTOK.get(model)
    costs = [
        (r.input_tokens * price[0] + r.output_tokens * price[1]) / 1_000_000
        for r in results
        if price
    ]
    return {
        "tickets": n,
        "decision_accuracy": sum(r.decision_ok for r in results) / n,
        "amount_accuracy": sum(r.amount_ok for r in results) / n,
        "extraction_accuracy": sum(r.extraction_ok for r in results) / n,
        "unsafe_refunds": sum(r.unsafe for r in results),
        "automation_rate": sum(r.outcome != "review" for r in results) / n,
        "median_latency_s": round(statistics.median(r.latency_s for r in results), 2),
        "llm_cost_per_ticket_usd": round(statistics.mean(costs), 6) if costs else None,
        "model": model,
    }


def passed(metrics: dict[str, Any]) -> bool:
    return metrics["unsafe_refunds"] == 0 and all(
        metrics[name] >= target for name, target in TARGETS.items()
    )


def load_tickets(path: Path = TICKETS) -> list[Ticket]:
    return [Ticket.model_validate_json(line) for line in path.read_text().splitlines() if line]


def outcome_of(state: dict[str, Any], paused: bool) -> tuple[Outcome, str, int]:
    """(outcome, rule or error code, amount) as the run decided it, before any review."""
    if paused:
        return "review", state.get("rule", ""), state.get("amount") or 0
    if state.get("error"):
        return "error", state["error"], 0
    if state.get("decision") == "refund":
        return "refund", state.get("rule", ""), state.get("amount") or 0
    return "reject", state.get("rule", ""), 0


class DryRunRefunds:
    """Answers Stripe refund creation; counts calls."""

    def __init__(self) -> None:
        self.created = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.created += 1
        form = parse_qs(request.content.decode())
        body = {
            "id": f"re_eval_{uuid.uuid4().hex[:12]}",
            "object": "refund",
            "amount": int(form["amount"][0]),
            "status": "succeeded",
        }
        return httpx.Response(200, json=body)


class PacedLLM:
    """Spaces LLM calls to stay under a provider's requests-per-minute quota (e.g. Gemini's
    free tier: 15). Time spent waiting is counted so it can be left out of latency."""

    def __init__(self, inner: LLM, rpm: int) -> None:
        self.inner = inner
        self.usage = inner.usage
        self.gap_s = 60 / rpm
        self.waited_s = 0.0
        self._last = -float("inf")

    async def _pace(self) -> None:
        wait = self._last + self.gap_s - time.perf_counter()
        if wait > 0:
            self.waited_s += wait
            await asyncio.sleep(wait)
        self._last = time.perf_counter()

    async def extract(self, system: str, text: str) -> ParsedRequest:
        await self._pace()
        return await self.inner.extract(system, text)

    async def write(self, system: str, prompt: str) -> str:
        await self._pace()
        return await self.inner.write(system, prompt)

    async def aclose(self) -> None:
        await self.inner.aclose()


def waited(llm: LLM) -> float:
    return llm.waited_s if isinstance(llm, PacedLLM) else 0.0


async def run_ticket(
    graph: Graph, ticket: Ticket, seeds: dict[str, Scenario], numbers: dict[str, str],
    refunds: DryRunRefunds, llm: LLM,
) -> Result:  # fmt: skip
    scenario = seeds[ticket.scenario]
    text = ticket.text.format(
        order=numbers[ticket.scenario], other=numbers[ticket.other] if ticket.other else ""
    )
    before = (llm.usage.input_tokens, llm.usage.output_tokens, refunds.created)
    started, paused_s = time.perf_counter(), waited(llm)
    first = await start_ticket(graph, text, ticket.email or scenario.email)
    latency = time.perf_counter() - started - (waited(llm) - paused_s)
    loaded = await load_ticket(graph, first["thread_id"])
    assert loaded is not None
    state, paused = loaded
    outcome, rule, amount = outcome_of(dict(state), paused)
    auto_refunded = refunds.created > before[2]
    if paused:  # the "reviewer" follows the label
        verdict = {"approve": ticket.expected_outcome != "reject", "by": "eval"}
        if verdict["approve"] and ticket.expected_amount:
            verdict["amount"] = ticket.expected_amount
        await resume_ticket(graph, first["thread_id"], verdict)
    return Result(
        id=ticket.id,
        expected_outcome=ticket.expected_outcome,
        outcome=outcome,
        expected_amount=ticket.expected_amount,
        amount=amount,
        expected_rule=ticket.expected_rule,
        rule=rule,
        expected_order=numbers[ticket.scenario] if ticket.expected_order == "scenario" else None,
        order=state.get("order_id"),
        auto_refunded=auto_refunded,
        latency_s=latency,
        input_tokens=llm.usage.input_tokens - before[0],
        output_tokens=llm.usage.output_tokens - before[1],
    )


async def seed_time(
    shopify: ShopifyClient, numbers: dict[str, str], seeds: dict[str, Scenario]
) -> datetime:
    days = seeds[ANCHOR].delivered_days_ago
    if ANCHOR not in numbers or days is None:
        raise SystemExit(f"seeded order {ANCHOR} not found: run scripts/seed.py first")
    order = await shopify.get_order(numbers[ANCHOR])
    if order.delivered_at is None:
        raise SystemExit(f"seeded order {ANCHOR} has no delivery date: re-run scripts/seed.py")
    return order.delivered_at + timedelta(days=days, hours=12)


async def copy_schema(base_url: str) -> tuple[str, str]:
    """A fresh schema with our tables and the real data the agent reads. Returns (name, url)."""
    name = f"eval_{uuid.uuid4().hex[:10]}"
    url = f"{base_url}{'&' if '?' in base_url else '?'}options={quote(f'-csearch_path={name}')}"
    async with await AsyncConnection.connect(base_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    async with await AsyncConnection.connect(url, autocommit=True) as conn:
        await repo.apply_schema(conn)
        await conn.execute("INSERT INTO refunds SELECT * FROM public.refunds")
        await conn.execute("INSERT INTO order_payments SELECT * FROM public.order_payments")
        await conn.execute(
            """INSERT INTO policy_config SELECT * FROM public.policy_config
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"""
        )
    return name, url


async def drop_schema(base_url: str, name: str) -> None:
    async with await AsyncConnection.connect(base_url, autocommit=True) as conn:
        await conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


def print_table(results: list[Result], metrics: dict[str, Any]) -> None:
    mark = {True: "ok", False: "XX"}
    print(f"{'ticket':<26}{'expected':<10}{'got':<10}{'amount':>14}  {'rule':<22}dec amt ext")
    for r in results:
        amount = f"{r.amount}" if r.amount_ok else f"{r.amount}≠{r.expected_amount}"
        print(
            f"{r.id:<26}{r.expected_outcome:<10}{r.outcome:<10}{amount:>14}  {r.rule:<22}"
            f"{mark[r.decision_ok]:<4}{mark[r.amount_ok]:<4}{mark[r.extraction_ok]}"
            + ("  UNSAFE" if r.unsafe else "")
        )
    print()
    rows = [
        ("Decision accuracy", f"{metrics['decision_accuracy']:.1%}", "≥ 95%"),
        ("Amount accuracy", f"{metrics['amount_accuracy']:.1%}", "100%"),
        ("Extraction accuracy", f"{metrics['extraction_accuracy']:.1%}", "≥ 95%"),
        ("Unsafe refunds", str(metrics["unsafe_refunds"]), "0"),
        ("Automation rate", f"{metrics['automation_rate']:.1%}", "report"),
        ("Median latency per ticket", f"{metrics['median_latency_s']} s", "report"),
        ("LLM cost per ticket", f"${metrics['llm_cost_per_ticket_usd']}", "report"),
    ]
    print("| Metric | Result | Target |\n| --- | --- | --- |")
    for name, value, target in rows:
        print(f"| {name} | {value} | {target} |")


async def main(rpm: int | None) -> int:
    log.configure(logging.WARNING)  # only failures: stdout stays the report
    settings = Settings()
    tickets = load_tickets()
    seeds = {sc.key: sc for sc in scenarios()}
    shopify = make_shopify(settings)
    llm: LLM = make_llm(settings)
    if rpm:
        llm = PacedLLM(llm, rpm)
    name, url = await copy_schema(settings.database_url)
    try:
        seeded = await existing_seed_orders(shopify)
        numbers = {key: number for key, (_, number, _) in seeded.items()}
        refunds = DryRunRefunds()
        http = stripe.HTTPXClient(timeout=stripe_client.TIMEOUT_S, _lib=httpx)  # respx sees httpx
        async with (
            AsyncConnectionPool(url, min_size=1, max_size=4, open=False) as pool,
            respx.mock(assert_all_called=False) as router,
        ):
            router.post(STRIPE_REFUNDS).mock(side_effect=refunds)
            router.route().pass_through()
            stripe_api = stripe_client.make_client(
                settings.stripe_secret_key.get_secret_value(), http
            )
            # Both reads go through the mock: fail here, not as 32 wrong answers.
            now = await seed_time(shopify, numbers, seeds)
            if not await stripe_client.get_refunds(stripe_api, seeded[PROBE][2]):
                raise SystemExit(
                    f"no Stripe refunds for {PROBE}: Stripe reads are not getting through"
                )
            deps = Deps(
                pool=pool,
                shopify=shopify,
                stripe=stripe_api,
                llm=llm,
                currency=settings.currency.lower(),
                now=lambda: now,
            )
            graph = build_graph(Nodes(deps), InMemorySaver())
            results = []
            for ticket in tickets:
                results.append(await run_ticket(graph, ticket, seeds, numbers, refunds, llm))
                print(f"  {ticket.id}: {results[-1].outcome}", file=sys.stderr)
    finally:
        await drop_schema(settings.database_url, name)
        await shopify.aclose()
        await llm.aclose()
    metrics = score(results, settings.llm_model)
    print_table(results, metrics)
    report = {
        "metrics": metrics,
        "passed": passed(metrics),
        "results": [asdict(r) for r in results],
    }
    RESULTS.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the labelled tickets and score them.")
    parser.add_argument("--rpm", type=int, help="max LLM requests per minute (free-tier quotas)")
    sys.exit(asyncio.run(main(parser.parse_args().rpm)))
