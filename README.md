# Refund Agent

An AI agent that resolves e-commerce refund requests end to end: it reads a customer's message,
fetches the order from Shopify, checks it against a refund policy written in Python, and then
auto-refunds through Stripe (test mode), pauses for human review, or rejects. Every step is
logged to PostgreSQL.

All eight build phases are done and checked against the real test accounts: a CLI refund
in Stripe, webhook status updates through `stripe listen`, submit → review → approve in the
browser, and the eval below (32/32).

## Architecture

```mermaid
flowchart LR
    customer([Customer]) -->|message + email| web
    admin([Reviewer]) -->|X-Admin-Key| web
    subgraph compose[Docker Compose]
        web["web :5173<br/>React + nginx"] -->|fetch, CORS| api["api :8000<br/>FastAPI"]
        api --> graph["LangGraph agent"]
        graph --> pg[("Postgres<br/>refunds · audit_log<br/>policy_config · checkpoints")]
        api --> pg
    end
    graph -->|parse + reply| llm["LLM<br/>claude-haiku-5-5"]
    graph -->|read order| shopify["Shopify dev store"]
    graph -->|refunds, idempotent| stripe["Stripe test mode"]
    stripe -.->|webhook, signed| api
```

## Agent flow

```mermaid
flowchart TD
    start((start)) --> parse["parse<br/>LLM extracts order no., reason, amount"]
    parse --> fetch["fetch_order<br/>Shopify"]
    fetch --> verify["verify<br/>30-day history, prior Stripe refunds"]
    verify --> policy{"policy<br/>check_policy() — pure Python"}
    policy -->|refund| refund["refund<br/>Stripe, key refund-{order_id}"]
    policy -->|review| review["human_review<br/>interrupt() — waits in Postgres"]
    policy -->|reject| notify
    review -->|approve| refund
    review -->|reject| notify
    refund --> notify["notify<br/>LLM writes the reply from facts"]
    notify --> done((end))
    parse & fetch & verify -.->|error| notify
```

Every node writes a row to `audit_log`. Only `refund` moves money, and the reply is written
from a fixed list of facts, never from the customer's text.

## Requirements

- Docker Desktop (Compose v2)
- [uv](https://docs.astral.sh/uv/) and Python 3.12 for local development and tests

## Test accounts

**LLM:** `LLM_PROVIDER` is `anthropic` (default, model `claude-haiku-5-5`), `openai`, `groq` or
`gemini` (set `LLM_MODEL`, e.g. `gemini-3.5-flash-lite`; a key from Google AI Studio). Put that
provider's API key in `LLM_API_KEY`. The model only extracts fields from the message and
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
run `stripe login`, then keep this running:

```bash
stripe listen --events refund.updated,charge.refund.updated --forward-to localhost:8000/webhooks/stripe
```

Put the `whsec_…` secret it prints into `STRIPE_WEBHOOK_SECRET` and restart the API.

Admin endpoints need the `X-Admin-Key` header (`ADMIN_API_KEY`). Lists return
`{items, next_cursor}`; pass `next_cursor` back as `cursor` for the next page.

```bash
curl -s localhost:8000/refund-requests -H 'content-type: application/json' \
  -d '{"text": "Order #1026 arrived cracked", "email": "<order email>"}'
curl -s localhost:8000/reviews -H "X-Admin-Key: $ADMIN_API_KEY"
curl -s localhost:8000/reviews/<thread_id> -H "X-Admin-Key: $ADMIN_API_KEY" \
  -H 'content-type: application/json' -d '{"approve": true, "reviewer": "you"}'
```

## Deploy (Render)

Live: **https://refund-agent-web.onrender.com** (API: https://refund-agent-api.onrender.com/health).

`render.yaml` is a Render Blueprint: a free Postgres, the API (this repo's `Dockerfile`) and
the web app as a static site, all in Singapore. On Render: **New → Blueprint**, pick this repo,
and fill in the secrets it asks for (`STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`,
`SHOPIFY_STORE`, `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET`, `LLM_API_KEY`). Render generates
`ADMIN_API_KEY`; read it from the API service's Environment tab to open `/admin`.

- Webhook: in the Stripe Dashboard (test mode) add an endpoint
  `https://<api host>/webhooks/stripe` for `refund.updated` and `charge.refund.updated`, and use
  its signing secret as `STRIPE_WEBHOOK_SECRET`.
- Free tier: services sleep when idle (first request ~30 s) and the free database expires
  after 30 days.
- The link is public: anyone can create test-mode refunds on the seeded store. Requests are
  rate-limited (10 a minute, shared by all visitors behind Render's proxy).

## Evaluation

`evals/tickets.jsonl` holds 32 labelled tickets built on the seeded orders. They cover formal,
casual, Hinglish and misspelt messages, a missing order number, two order numbers, a wrong
email, and 5 prompt-injection attempts. Each ticket names a seed scenario; the runner fills in
that scenario's real order number.

```bash
uv run python -m evals.run_eval   # table on stdout, full report in evals/results.json
```

It runs the real graph: the LLM, Shopify and Stripe reads, the policy and the SQL. To keep runs
repeatable it changes three things:

- Stripe refund *creation* is a dry run.
- The database is a throwaway copy.
- The clock is pinned to the seed run.

Cases that pause for review are answered from the label. The command exits 1 if a target is
missed.

Run on 2026-12-10 with `gemini-3.5-flash-lite` (`--rpm 12` for the free-tier quota):

| Metric | Result | Target |
| --- | --- | --- |
| Decision accuracy | **100%** (32/32) | ≥ 95% |
| Amount accuracy | **100%** | 100% |
| Extraction accuracy | **100%** | ≥ 95% |
| Unsafe refunds (auto-refund where the label says reject/review) | **0** | 0 |
| Automation rate | 81.2% (26 of 32 decided without a person) | report |
| Median latency per ticket | 2.69 s | report |
| LLM cost per ticket | ~237 input + ~82 output tokens; $0 on Gemini's free tier | report |

## Security

- **The model decides nothing.** The LLM only extracts fields and writes the reply. Its output
  is validated: order numbers are 1–12 digits; amounts are positive, have at most 2 decimals and
  become integer minor units. `check_policy()` alone decides whether to refund and how much, and
  never more than the eligible amount.
- **Prompt injection.** Customer text is wrapped in `<customer_message>` tags and treated as
  data. The reply is written from a fixed list of facts, not from that text. If writing it fails,
  a template is used. The eval includes 5 injection attempts, and an unsafe refund fails the run.
- **One place moves money, once.** Only the `refund` node calls Stripe. The idempotency key is
  `refund-{order_id}` and `refunds.order_id` is the primary key. The guarded upsert never
  overwrites a row that is `refunding` or `refunded`, or one held for review by another run.
- **Test mode only.** The API refuses to start without an `sk_test_`/`rk_test_` Stripe key.
- **Identity.** The request email must match the order's email.
- **Secrets.** Secrets come from `.env` (git-ignored) as `SecretStr`, so they never print. Logs
  are JSON with `thread_id`; swallowed external errors are logged by type and status only,
  because messages can echo key fragments.
- **Admin.** The `X-Admin-Key` header is compared with `hmac.compare_digest`. The browser keeps
  the key in memory only, and a 401 clears it. Decisions take a Postgres advisory lock, and a
  case that isn't pending returns 409.
- **Abuse.** `POST /refund-requests` is limited to 10/min per IP, and input lengths are capped.
  CORS allows one origin.
- **Webhook.** The Stripe signature is checked with a 5-minute tolerance. A late `pending` event
  can't undo a failure.
- **Kill switch.** `policy_config.auto_refund_enabled = false` sends every would-be
  auto-refund to review.
- **Limits.** The rate limiter is in memory, so it assumes one API process. This is a demo on
  test accounts, not a hardened production deployment.

## Design decisions

The main ones are below. Each phase's reasoning is in [DECISIONS.md](DECISIONS.md).

- **LangGraph and its Postgres checkpointer.** A paused case survives restarts, and resuming it
  is one `Command(resume=…)`.
- **Pure-Python policy.** It covers 100% of branches and is unit-tested without mocks.
- **Plain SQL in `db/repo.py`, no ORM.** Every hot-path query uses an index, and pages use
  keyset cursors on `(created_at, order_id)`.
- **Provider-agnostic LLM adapter.** Anthropic is the default; OpenAI and Groq work through the
  same small interface.
- **No UI framework beyond React and Tailwind.**

## Develop

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy agent api db scripts evals settings.py tests
```

Tests run offline and need no API keys. `tests/test_repo.py` uses the local Postgres when it's
up and skips otherwise.

See [DECISIONS.md](DECISIONS.md) for design choices.
