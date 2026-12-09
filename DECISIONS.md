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

## Phase 2 — tools and seed

- **`order_id` is the Shopify order number** ("1043", what customers quote), not Shopify's
  internal id. `get_order` looks up by `name` (`#1043`) with an exact-match check, then fetches
  product types (one batched call) and the delivery metafield concurrently: 3 requests, no N+1.
- **Shopify REST is "legacy" but still supported** in current versions; kept as the spec asks.
  Default `SHOPIFY_API_VERSION` is `2026-10`: `2025-01` is past Shopify's 12-month support.
- **Two Shopify auth modes.** Dev Dashboard apps no longer show a static `shpat_` token, so the
  client also supports the client-credentials grant (`SHOPIFY_CLIENT_ID`/`SECRET`) and caches the
  24 h token. A static `SHOPIFY_TOKEN` still works.
- **`delivered_at` comes from an order metafield** (`refund_agent.delivered_at`), written at order
  creation, because Shopify cannot backdate fulfillments. Metafields can't be set by customers
  (unlike note attributes). Fallback: a fulfillment with `shipment_status == "delivered"`.
  The seed also creates a delivered fulfillment for realism; it is cosmetic and best-effort.
- **Product type** comes from the product (`product_type`), or `gift_card` if the line item is a
  Shopify gift card. Order line items don't carry the type themselves.
- **Money from Shopify** is parsed with `Decimal` to exact minor units; more than 2 decimals is
  an error (2-decimal currencies like INR/USD assumed).
- **Retries:** reads retry up to 2× on timeouts, 429 and 5xx with backoff/`Retry-After`; writes
  retry only on 429 (the request wasn't processed), so a slow POST can't create duplicates.
  Stripe uses the SDK's own retries (2), which reuse the idempotency key.
- **Prior refunds:** `verify` will take `max(DB, Stripe)` of refunded amounts; Stripe refunds
  in `succeeded`, `pending` or `requires_action` count.
- **Seed idempotency:** orders tagged `seed:<key>`; the PaymentIntent id is stored in a note
  attribute so `order_payments` can be rebuilt. Existing orders are skipped, not repaired.
  If a run dies between creating a PaymentIntent and its Shopify order, re-running leaves an
  orphan test-mode PaymentIntent (harmless).
- **Seed moves money outside the `refund` node** for its "already refunded" fixtures. That is
  test-data setup, uses the same `refund-{order_id}` key, and never runs in the app.
- **Seed scenario counts:** 25 normal, 5 high-value, 4 outside window, 3 non-refundable,
  3 mixed, 3 for the repeat customer (2 refunded + 1 new), 2 already refunded, 1 unpaid,
  1 cancelled, 2 unfulfilled (one claiming non-delivery → review). 49 in total.
- **Order dates aren't backdated** (only delivery is), which keeps orders inside Shopify's
  default 60-day API window.
- **Protected customer data: Level 1 + Email only.** Orders need Level 1; the identity check
  needs the order email. Names, phone and address aren't requested (data minimisation).
