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

## Phase 1 — policy engine

- **`RefundRequest`, not `Request`.** Avoids confusion with FastAPI's `Request`.
- **Pydantic models for `Order`/`LineItem`/`RefundRequest`, dataclasses for `Decision` and
  `PolicyConfig`.** Order data comes from outside (Shopify, LLM), so it gets validation: money
  fields are strict non-negative `int` (a float like `199.0` is rejected, not coerced) and
  datetimes must be timezone-aware.
- **`LineItem.discount` is the discount allocated to the whole line**, not per unit:
  line net = `price × qty − discount`, floored at 0.
- **Rule 2 "already refunded"** = Shopify `financial_status == "refunded"`, or prior refunds
  (DB + Stripe, summed by `verify`) ≥ the order total (lines + shipping).
- **Rule 3 accepts `paid` and `partially_refunded`.** Refunds go through Stripe, so a partial
  refund may already show in Shopify; the remainder is still refundable (eligible already
  subtracts `prior_refunded`). Anything else, or a set `cancelled_at`, is `not_paid`.
- **Day counting** uses `(now - delivered_at).days`, which floors: 30 days 23 hours is day 30.
- **`requested_amount` of 0 or missing** means "the full eligible amount".
- **Rejects carry `amount = 0`** but still report `eligible`, which helps admins on review.
- **Rule 4 review (`delivery_dispute` on an undelivered order)** uses the normal amount rules,
  so shipping is not included (reason is `not_delivered`). An admin can approve up to eligible.
- **Kill switch fails safe.** `auto_refund_enabled` is on only when the stored JSON value is
  literally `true`; a string like `"false"` or any other value turns auto-refunds off.
