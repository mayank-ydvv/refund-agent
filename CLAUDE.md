# refund-agent

AI agent (LangGraph) that resolves refund requests: Shopify order → Python policy → Stripe
test-mode refund, human review, or reject. Built phase by phase from the spec; stop after each
phase. Commit each finished step. Design choices go in `DECISIONS.md`.

## Stack
Python 3.12 + uv, FastAPI, psycopg 3 (async pool), Postgres 16, Docker Compose.
Stripe SDK (async, HTTPXClient), httpx, respx in tests. Later: LangGraph, React in `web/`.

## Commands
- `uv sync` — install
- `uv run pytest -q` — tests (offline)
- `uv run ruff check . && uv run ruff format --check .` — lint/format
- `uv run mypy agent api db scripts settings.py tests` — types (strict)
- `uv run python scripts/seed.py` — seed Stripe + Shopify + DB (needs real test creds)
- `uv run pytest -q tests/test_policy.py --cov=agent.policy --cov-branch --cov-fail-under=100` — policy must stay at 100% branch coverage
- `docker compose up -d --build` — postgres + api on :8000
- `docker compose exec postgres psql -U refund` — DB shell (no local psql)

## Layout
- `settings.py` — all env config; refuses non-test Stripe keys
- `api/main.py` — `create_app()`, lifespan applies `db/schema.sql`; `api/deps.py` — DB pool
- `agent/policy.py` — `check_policy()` (pure) + Order/LineItem/RefundRequest/PolicyConfig/Decision
- `agent/tools/shopify.py` — `get_order(number)`, retries; `stripe_client.py` — refunds
- `db/repo.py` — all SQL; `db/schema.sql` — idempotent schema + policy_config defaults
- `scripts/seed.py` — 49 scenarios, idempotent via `seed:<key>` tags
- `tests/` — `conftest.py` `env` fixture isolates env vars and cwd (no `.env` leak)

## Rules (from spec)
- LLM only parses text and writes replies; `check_policy()` decides refunds.
- Money moves only in the `refund` node; idempotency key `refund-{order_id}`.
- Integer minor units for money; never floats.
- No secrets in code or logs; `SecretStr` for keys.
- Every external call: async, 10 s timeout, ≤2 retries.

## Gotchas
- `create_app(pool_factory=..., apply_schema=False)` is how tests stub the DB.
- Dependencies are pinned exactly (`uv add --bounds exact`).
- `order_id` everywhere = Shopify order number ("1043"), not Shopify's internal id.
- `tests/test_repo.py` needs local Postgres (`docker compose up -d postgres`), else skips.
