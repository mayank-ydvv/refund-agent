# Refund Agent

An AI agent that resolves e-commerce refund requests end to end: it reads a customer's message,
fetches the order from Shopify, checks it against a refund policy written in Python, and then
auto-refunds through Stripe (test mode), pauses for human review, or rejects. Every step is
logged to PostgreSQL.

> Work in progress — built in phases. Done: **Phase 0** (scaffold), **Phase 1** (pure refund policy engine, 100% branch-covered),
> **Phase 2** (async Shopify/Stripe clients, DB repo, idempotent seed script), **Phase 3** (LangGraph
> agent, LLM adapter, audit log, CLI), **Phase 4** (human review with a Postgres checkpointer, full API), **Phase 5** (Stripe webhook), **Phase 6** (customer page + admin dashboard).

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
only while this process runs; the API keeps them in Postgres.

## Frontend

`web/` is a Vite + React + TypeScript app with Tailwind.

- **`/`** — customer form. Shows the agent's reply with a status badge, and checks back every 5 s
  while a person reviews the case.
- **`/admin`** — asks for the admin key (kept in memory only), then shows tabs: **Pending** (queue;
  a row opens the case with order, message, timeline, an amount capped at the eligible amount, and
  Approve / Reject), **History** (filter by status) and **Stats** (automation rate, totals, top
  rules).

```bash
docker compose up -d --build        # postgres + api :8000 + web :5173
# or, for development with hot reload (stop the web container first):
cd web && pnpm install && pnpm dev  # http://localhost:5173
cd web && pnpm test && pnpm run lint && pnpm run build
```

The browser calls the API at `VITE_API_URL` (default `http://localhost:8000`); the API accepts
that one origin (`WEB_ORIGIN`).

## API

| Method & path | Auth | Purpose |
| --- | --- | --- |
| `POST /refund-requests` `{text, email}` | public, 10/min per IP | Run the agent; returns `{thread_id, status, message, amount?}` |
| `GET /refund-requests/{thread_id}` | public | Current status and customer message |
| `GET /reviews?status=pending&limit=&cursor=` | admin | Paused cases, oldest first |
| `GET /reviews/{thread_id}` | admin | Case: order, rule, amounts, audit trail |
| `POST /reviews/{thread_id}` `{approve, amount?, reviewer}` | admin | Resume the paused run; 409 if not pending |
| `GET /refunds?limit=&cursor=` | admin | History, newest first |
| `GET /stats` | admin | Counts by status, automation rate, total refunded |
| `POST /webhooks/stripe` | Stripe signature | Reconciles refund status from `refund.updated` / `charge.refund.updated` |
| `GET /health` | public | DB + config check |

To forward Stripe test events locally, install the [Stripe CLI](https://docs.stripe.com/stripe-cli),
run `stripe login`, then `stripe listen --forward-to localhost:8000/webhooks/stripe`. Put the
`whsec_…` secret it prints into `STRIPE_WEBHOOK_SECRET` and restart the API.

Admin endpoints need the `X-Admin-Key` header (`ADMIN_API_KEY`). Lists return
`{items, next_cursor}`; pass `next_cursor` back as `cursor` for the next page.

```bash
curl -s localhost:8000/refund-requests -H 'content-type: application/json' \
  -d '{"text": "Order #1026 arrived cracked", "email": "<order email>"}'
curl -s localhost:8000/reviews -H "X-Admin-Key: $ADMIN_API_KEY"
curl -s localhost:8000/reviews/<thread_id> -H "X-Admin-Key: $ADMIN_API_KEY" \
  -H 'content-type: application/json' -d '{"approve": true, "reviewer": "you"}'
```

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
