# Refund Agent

An AI agent that resolves e-commerce refund requests end to end: it reads a customer's message,
fetches the order from Shopify, checks it against a refund policy written in Python, and then
auto-refunds through Stripe (test mode), pauses for human review, or rejects. Every step is
logged to PostgreSQL.

> Work in progress — built in phases. Done: **Phase 0** (scaffold), **Phase 1** (pure refund policy engine, 100% branch-covered),
> **Phase 2** (async Shopify/Stripe clients, DB repo, idempotent seed script), **Phase 3** (LangGraph
> agent, LLM adapter, audit log, CLI).

## Requirements

- Docker Desktop (Compose v2)
- [uv](https://docs.astral.sh/uv/) and Python 3.12 for local development and tests

## Test accounts

**LLM:** `LLM_PROVIDER` is `anthropic` (default, model `claude-haiku-5-5`), `openai` or `groq`;
put that provider's API key in `LLM_API_KEY`. The model only extracts fields from the message and
writes the reply; refunds are decided by code.

**Stripe (test mode):** copy the test secret key (`sk_test_…`) from the Stripe dashboard into
`STRIPE_SECRET_KEY`. Live keys are refused at startup.

**Shopify (development store):** create a dev store, then an app for it in the Shopify Dev
Dashboard with these Admin API scopes:

- `read_orders`, `write_orders`
- `read_products`, `write_products`
- `read_merchant_managed_fulfillment_orders`, `write_merchant_managed_fulfillment_orders`
- `read_fulfillments`, `write_fulfillments`

Install it on the store and put the app's client ID and secret in `SHOPIFY_CLIENT_ID` /
`SHOPIFY_CLIENT_SECRET` (the client fetches and refreshes a 24 h token itself). If you have a
static Admin API token instead, set `SHOPIFY_TOKEN`.

Orders are protected customer data: in the app's **Settings → Access requests → Protected
customer data → Manage**, select Level 1 and the Level 2 **Email** field (reason: customer
service) and save. Without it `orders.json` returns 403. Dev stores need no review.

## Seed test data

```bash
docker compose up -d postgres
uv run python scripts/seed.py
```

Creates about 50 orders covering every policy rule: a Stripe PaymentIntent for each, the
Shopify order, its `order_payments` row and any prior refunds. It then fetches every order back,
runs the policy and prints a table of expected vs actual decisions. Safe to re-run: orders are
tagged `seed:<key>` and skipped once created. Dev stores allow about 5 new orders a minute, so a
first run takes about 10–15 minutes; the script waits out each 429 itself.

## Run

```bash
cp .env.example .env   # fill in test-mode keys; STRIPE_SECRET_KEY must start with sk_test_ or rk_test_
docker compose up -d --build
curl localhost:8000/health   # {"status":"ok","db":"ok","config":"ok"}
```

## Resolve a request from the command line

```bash
docker compose up -d postgres
uv run python -m agent.run "Order #1004 arrived with a cracked lid, refund please" <order email>
```

Prints `{thread_id, status, message, amount}`; `status` is `refunded`, `pending_review`,
`rejected` or `error`. Every step is written to `audit_log`. Cases that need review stay paused
only while this process runs; the API (Phase 4) keeps them in Postgres.

## Develop

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy agent api db scripts settings.py tests
```

Tests run offline and need no API keys. `tests/test_repo.py` uses the local Postgres when it's
up and skips otherwise.

See [DECISIONS.md](DECISIONS.md) for design choices.
