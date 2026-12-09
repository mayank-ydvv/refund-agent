# refund-agent

AI agent (LangGraph) that resolves refund requests: Shopify order → Python policy → Stripe
test-mode refund, human review, or reject. Built phase by phase from the spec; stop after each
phase. Commit each finished step. Design choices go in `DECISIONS.md`.

## Stack
Python 3.12 + uv, FastAPI, psycopg 3 (async pool), Postgres 16, Docker Compose.
Later phases: LangGraph, Stripe SDK, httpx, React + Vite + Tailwind in `web/`.

## Commands
- `uv sync` — install
- `uv run pytest -q` — tests (offline)
- `uv run ruff check . && uv run ruff format --check .` — lint/format
- `uv run mypy agent api settings.py tests` — types (strict)
- `uv run pytest -q tests/test_policy.py --cov=agent.policy --cov-branch --cov-fail-under=100` — policy must stay at 100% branch coverage
- `docker compose up -d --build` — postgres + api on :8000
- `docker compose exec postgres psql -U refund` — DB shell (no local psql)

## Layout
- `settings.py` — all env config; refuses non-test Stripe keys
- `api/main.py` — `create_app()`, lifespan applies `db/schema.sql`; `api/deps.py` — DB pool
- `agent/policy.py` — `check_policy()` (pure) + Order/LineItem/RefundRequest/PolicyConfig/Decision
- `db/schema.sql` — idempotent schema + policy_config defaults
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
