# refund-agent

AI agent (LangGraph) that resolves refund requests: Shopify order → Python policy → Stripe
test-mode refund, human review, or reject. Built phase by phase from the spec; announce each
phase and keep going. Commit each finished step. Design choices go in `DECISIONS.md`.

## Stack
Python 3.12 + uv, FastAPI, psycopg 3 pool, Postgres 16, Compose. LangGraph 1.3, anthropic SDK
(default `claude-haiku-5-5`), Stripe SDK, httpx; respx in tests. `web/`: Vite+React+TS, Tailwind, pnpm.

## Commands
- `uv run pytest -q` (offline); `uv run ruff check . && uv run ruff format --check .`;
  `uv run mypy agent api db scripts evals settings.py tests` (strict)
- `uv run pytest -q tests/test_policy.py --cov=agent.policy --cov-branch --cov-fail-under=100`
- `uv run python scripts/seed.py` — seed Stripe + Shopify + DB (real test creds, ~12 min)
- `uv run python -m agent.run "text" email` — one ticket; `uv run python -m evals.run_eval` — eval
- Deploy: `render.yaml` Blueprint (README "Deploy"). `docker compose up -d --build` — postgres, api :8000, web :5173; web dev: `cd web && pnpm dev`
  (checks: `pnpm test`, `pnpm run lint`, `pnpm run build` which runs `tsc -b`)

## Layout
- `settings.py` — env config, refuses non-test Stripe keys
- `api/main.py` — routes; `api/deps.py` — `open_runtime` (2 pools + `AsyncPostgresSaver`), auth
- `agent/policy.py` — `check_policy()` (pure); `agent/state.py` — graph `State`
- `agent/nodes.py` — `Nodes` (parse…notify) over `Deps`; reply facts/templates
- `agent/graph.py` — `build_graph`, `start_ticket`/`resume_ticket`, `open_deps`
- `agent/llm.py` — Anthropic / OpenAI-compatible (openai, groq, gemini); `agent/tools/` — Shopify, Stripe
- `db/repo.py` — all SQL (`save_refund` never overwrites refunding/refunded)
- `scripts/seed.py` — 49 scenarios; `evals/` — tickets, runner (dry-run refunds, temp schema)
- `web/src/` — `CustomerPage`, `admin/` (tabs, `CaseDrawer`, `session.ts` hooks), `lib/api.ts`

## Rules (from spec)
- LLM parses/replies only; `check_policy()` decides; money moves only in `refund` (`refund-{id}` key).
- Integer minor units; no secrets in code/logs; external calls: 10 s timeout, ≤2 retries.

## Gotchas
- Stripe prefers `httpx2`; respx only mocks `httpx`: tests use `tests.fakes.stripe_for_respx()`.
- `order_id` = Shopify order number ("1043"); money is integer minor units in the UI too.
- Tests swap `agent.nodes.repo`/`api.main.repo` for `tests/fakes.FakeRepo`; API tests pass a fake runtime
  to `create_app`; `test_restart.py` uses real Postgres + the saver (skips if it's down).
