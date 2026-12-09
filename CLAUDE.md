# refund-agent

AI agent (LangGraph) that resolves refund requests: Shopify order → Python policy → Stripe
test-mode refund, human review, or reject. Built phase by phase from the spec; announce each
phase and keep going. Commit each finished step. Design choices go in `DECISIONS.md`.

## Stack
Python 3.12 + uv, FastAPI, psycopg 3 pool, Postgres 16, Compose. LangGraph 1.3, anthropic SDK
(default `claude-haiku-5-5`), Stripe SDK, httpx; respx in tests. Later: React in `web/`.

## Commands
- `uv sync`; `uv run pytest -q` (offline); `uv run ruff check . && uv run ruff format --check .`
- `uv run mypy agent api db scripts settings.py tests` — types (strict)
- `uv run pytest -q tests/test_policy.py --cov=agent.policy --cov-branch --cov-fail-under=100`
- `uv run python scripts/seed.py` — seed Stripe + Shopify + DB (real test creds, ~12 min)
- `uv run python -m agent.run "text" email` — one ticket end to end (needs LLM key)
- `docker compose up -d --build` — postgres + api :8000; `docker compose exec postgres psql -U refund`

## Layout
- `settings.py` — env config, refuses non-test Stripe keys
- `api/main.py` — routes; `api/deps.py` — `open_runtime` (2 pools + `AsyncPostgresSaver`), auth
- `agent/policy.py` — `check_policy()` (pure); `agent/state.py` — graph `State`
- `agent/nodes.py` — `Nodes` (parse…notify) over `Deps`; reply facts/templates
- `agent/graph.py` — `build_graph`, `start_ticket`/`resume_ticket`, `open_deps`
- `agent/llm.py` — `AnthropicLLM` / `OpenAICompatibleLLM`, `ParsedRequest`
- `agent/tools/` — Shopify (`get_order`), Stripe (`create_refund`, `get_refunds`)
- `db/repo.py` — all SQL (`save_refund` never overwrites refunding/refunded)
- `scripts/seed.py` — 49 scenarios; `tests/fakes.py` — in-memory repo/Shopify/LLM

## Rules (from spec)
- LLM only parses text and writes replies; `check_policy()` decides refunds.
- Money moves only in the `refund` node; idempotency key `refund-{order_id}`.
- Integer minor units; no secrets in code/logs; external calls: 10 s timeout, ≤2 retries.

## Gotchas
- Stripe prefers `httpx2` (pulled in by anthropic); respx only mocks `httpx`, so tests build
  Stripe via `tests.fakes.stripe_for_respx()`.
- `order_id` everywhere = Shopify order number ("1043"), not Shopify's internal id.
- Tests swap `agent.nodes.repo`/`api.main.repo` for `FakeRepo`; API tests pass a fake runtime
  to `create_app`; `test_restart.py` uses real Postgres + the saver (skips if it's down).
