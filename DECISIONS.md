# Decisions

Choices made where the spec was open or where it was deliberately departed from.

## Phase 0

- **Python 3.12 via uv.** Spec says 3.11+; the workspace standard is uv with 3.12+.
  Dependencies are pinned exactly in `pyproject.toml`; `uv.lock` is committed.
- **Dependencies added only when used.** Phase 0 has FastAPI, uvicorn, psycopg (+pool) and
  pydantic-settings. LangGraph, Stripe, httpx etc. arrive in the phase that first imports them.
- **`settings.py` at the repo root** (not in the spec layout). The API, agent tools, seed script
  and eval all need the same config and the test-key guard; keeping it out of `api/` stops the
  agent from importing the API layer.
- **Test-key guard in `Settings`.** Loading settings fails unless `STRIPE_SECRET_KEY` starts
  with `sk_test_`/`rk_test_`, so the API (and later the seed/eval scripts) cannot start with a
  live key. All keys are `SecretStr`, so they never appear in reprs or logs.
- **Schema applied by the API on startup**, not via `docker-entrypoint-initdb.d`. `schema.sql`
  is idempotent, so one path works for fresh and existing volumes.
- **Spec folders created when filled.** `agent/`, `scripts/`, `evals/`, `web/` appear in the
  phase that fills them, rather than as empty stubs in Phase 0. The `web` Compose service is
  added in Phase 6.
- **`/health`** runs `SELECT 1` with a 2 s pool timeout and returns 503 if the DB is down.
  Config is validated at startup, so a running app always reports `"config": "ok"`.
- **Postgres port 5432 is published** so `scripts/seed.py` and the eval can run from the host.
- **Test client warning filtered.** Starlette warns about `httpx` in its TestClient; httpx stays
  because the agent's external calls use async httpx (spec).
