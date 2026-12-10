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

## Phase 3 — graph

- **LLM: Claude Haiku 5.5 by default** (`LLM_PROVIDER=anthropic`, `claude-haiku-5-5`), per the
  workspace rule to use Claude for AI features; `openai` and `groq` still work. Anthropic goes
  through the official SDK (`messages.parse` with the Pydantic schema); OpenAI and Groq share
  one OpenAI-compatible call over httpx (strict `json_schema`), so no second SDK.
- **The LLM's output is validated by code**: order number must be digits (a leading `#` is
  stripped); the amount must be a positive decimal with ≤2 places, converted with `Decimal`.
  One retry on an invalid parse, then `error=unparseable`. No order number → `missing_order_id`.
- **Customer text is wrapped in `<customer_message>` tags** (the tag can't be closed from
  inside) and the system prompt treats it as data. The reply prompt never contains customer
  text: only facts built by code (outcome, formatted amount, plain-words reason, next steps).
- **Holding reply on review is a template, not an LLM call.** The graph pauses before `notify`,
  so `policy` writes a fixed "being reviewed" message; `notify` writes the final reply after the
  reviewer decides. Internal rule names (e.g. `frequent_refunder`) never reach the customer.
- **If the reply LLM fails, a deterministic template is sent** (audit records `reply_source`).
- **The refund node claims the row before calling Stripe**: `save_refund` writes `refunding`
  only if the order has no `refunding`/`refunded` row (one guarded `INSERT … ON CONFLICT … WHERE`).
  A concurrent or repeated run gets `refund_in_progress` and Stripe isn't called. A `failed`
  refund can be retried; the same idempotency key makes Stripe return the original if it went
  through.
- **Rejections and pending reviews are written to `refunds` too** (status `rejected` /
  `pending_review`) for the dashboard; the guard means they can't overwrite a real refund.
- **Errors → status `error`** for anything that stops the flow (order not found, Shopify/Stripe
  down, no payment record). External API errors are caught in nodes; a DB failure still raises,
  since nothing can be audited without the DB.
- **Prior refunds = max(our DB, Stripe)** for the order's PaymentIntent.
- **Nodes are methods on `Nodes(deps)`**; tests swap `agent.nodes.repo` for an in-memory fake and
  mock Stripe with respx. The CLI uses `InMemorySaver`; Phase 4 swaps in the Postgres saver.
- **Stripe's HTTP client is injectable** (`make_client(key, http_client)`): Stripe 17 prefers
  `httpx2` once installed (anthropic depends on it) and respx can't see `httpx2`, so tests pass a
  client built on `httpx`. Production uses Stripe's default.
- **A case waiting for review belongs to its run.** `save_refund` also refuses to overwrite a
  `pending_review` row from another thread, so a second ticket (a duplicate, or someone with
  the wrong email) gets `refund_in_progress` instead of knocking the paused case out of the
  review queue or replacing its `thread_id`.
- **A reply cut off at max tokens counts as an LLM failure** (template reply instead).
- **JSON logs on stderr** (`agent/log.py`), one per node with `thread_id`. Swallowed external
  errors are logged by type and HTTP status only, because error messages can echo key
  fragments.

## Phase 4 — human review + API

- **Two DB pools.** The Postgres checkpointer needs `autocommit` and dict rows; the repo uses
  tuple rows in transactions. A small second pool keeps them apart rather than changing every
  query. Checkpoint tables live next to ours (`checkpointer.setup()` at startup).
- **One reviewer decision at a time.** `POST /reviews/{id}` takes a transaction-scoped advisory
  lock on the thread (`pg_try_advisory_xact_lock`), then checks the case is still paused, then
  resumes the graph. A second, concurrent or later decision gets 409, and so does any case
  that isn't waiting for review.
- **Customer status comes from the checkpointer** (`GET /refund-requests/{id}`), so it shows
  exactly what the run did; thread ids are UUIDs (bad ids → 422, unknown → 404).
- **Keyset pagination on `(created_at, order_id)`**: the cursor is opaque base64 of both, so
  ties can't skip or repeat rows. `/reviews` is oldest-first (partial index `refunds_pending`),
  `/refunds` newest-first (new index `refunds_created`). Only `status=pending` exists for
  `/reviews`; other values → 422.
- **`/stats`**: counts by status, `automation_rate` = share of finished cases (refunded or
  rejected) decided with no reviewer, and total refunded. It's a GROUP BY over `refunds`, fine
  for an admin page.
- **Rate limit: 10 requests/minute per client IP, in memory.** Right for one API process; behind a
  proxy or with several workers it would need the forwarded IP and a shared store. In Docker
  Desktop all host traffic arrives from one gateway IP.
- **Admin auth**: `X-Admin-Key` compared with `hmac.compare_digest`; missing or wrong → 401.
- **Customer email is checked loosely** (`x@y.z` shape, ≤254 chars) rather than adding an
  email-validation dependency; the identity check against the order is what matters.

## Phase 5 — Stripe webhook

- **`POST /webhooks/stripe`** verifies `Stripe-Signature` with `STRIPE_WEBHOOK_SECRET`
  (Stripe's 5-minute tolerance stops replays); bad or missing signature → 400, nothing written.
- **Handles `refund.updated` and `charge.refund.updated`.** Stripe `succeeded`/`pending`/`requires_action` →
  `refunded`, `failed`/`canceled` → `failed`; other events and statuses get 200 and are ignored,
  so Stripe doesn't retry them.
- **Matched by refund id, or by order for a stuck run.** If a run stopped after Stripe made the
  refund but before we stored its id (row still `refunding`, no id), the event's
  `metadata.order_id` finds the row and records both id and status. Every change is written to
  `audit_log` under the case's thread (node `webhook`).
- Unknown refunds (made outside the agent) are acknowledged and ignored.
- **Out-of-order events.** Stripe doesn't guarantee delivery order, so a `failed` row only
  changes on a settled status (`succeeded`/`failed`/`canceled`); a late `pending` can't turn a
  failure back into `refunded`.
- **Customers see a refund that failed after the run.** The run's checkpoint ends at
  `refunded`; `GET /refund-requests/{id}` (and the admin case view) check the run's `refunds`
  row and show `failed` with a "we'll contact you" message when the webhook has failed it.

## Phase 6 — frontend

- **The browser calls the API directly, with CORS for one origin** (`WEB_ORIGIN`, default
  `http://localhost:5173`; methods GET/POST, headers `Content-Type`/`X-Admin-Key`, no
  credentials). A reverse proxy would make every customer share the proxy's IP for the rate
  limit, or, if it trusted `X-Forwarded-For`, let anyone spoof it. CORS is built from
  `Settings` on the first request (`api/cors.py`), because settings load at startup.
- `/refunds?status=` filters history (index `refunds_status_created` keeps the keyset scan);
  `/stats` adds amounts per status, the currency and the top 5 decision rules.
- **No router, fetch library or UI kit.** Two paths (`/`, `/admin`) are a `pathname` check;
  data loading is two small hooks (`useLoad`, `usePaged`) whose loading state is derived from
  "has the result for this request arrived", not set inside effects.
- **Admin key lives in React state only**: never storage or the URL; any 401 drops it and
  shows the key form again. The reviewer's name is asked for once and sent with each decision.
- **Amounts are typed as text and parsed to integer minor units** by splitting digits
  (`parseMinor`), never through floats; the approve button is disabled above the eligible
  amount (the API also caps it).
- **Compose `web`** is nginx serving the build, with an SPA fallback so `/admin` survives a
  refresh. It uses :5173 like `pnpm dev`, so the API's single allowed origin fits both.

## Phase 7 — evaluation + docs

- **Tickets name seed scenarios, not order numbers** (`"scenario": "normal-03"`, `{order}` in
  the text): order numbers depend on the store the seed ran against. Extra fields beyond the
  spec's: `scenario`, `other` (a second order in the text), `email` override, `expected_order`.
- **Repeatable runs.** Refund creation is a dry run (respx answers `POST /v1/refunds`; every
  other request goes to the real APIs), the DB is a throwaway schema copied from the real one,
  and `now` is pinned to the seed run (a seeded order's delivery date + its age). The only
  thing still tied to the calendar is the 30-day refund history (SQL `now()`): re-seed if the
  seed is more than a few weeks old.
- **Unsafe refund** = a refund created before any human review on a ticket labelled
  reject/review/error. Review cases are answered from the label afterwards.
- **Cost** comes from the adapters' token counts × the model's price per MTok
  (Haiku 5.5: $0.10 / $0.50 for prompts ≤ 100K tokens); unknown models report none.
- **Seed orders reserved for live checks.** The tickets use `normal-01`–`normal-15`,
  `normal-25` and `high-1/2/3/5`, and a real refund turns those tickets into
  `already_refunded`. Manual checks that really refund use `normal-16`–`normal-23` (CLI) and
  `high-4` (browser pause → approve).
- `decision_ok` needs the right outcome *and* the right rule, so an `unparseable` error doesn't
  count as `missing_order_id`. The runner checks that Shopify and Stripe reads reach the real
  APIs through the mock before running any ticket.
- **Gemini via its OpenAI-compatible endpoint** (`LLM_PROVIDER=gemini`,
  `https://generativelanguage.googleapis.com/v1beta/openai`), using the same adapter as OpenAI and
  Groq, rather than a second SDK. Its structured output takes `response_format: json_schema`. Some
  reports say Gemini can ignore parts of a schema, so the reply is still validated with
  `ParsedRequest` and a bad one is an `LLMError`. The eval has no Gemini price, so it reports no
  cost for it.
- **A blocked reject isn't an error.** Found in the live check: re-sending a request for an
  order already refunded got "a refund is already being processed". The policy rejects it
  (`already_refunded`), the `rejected` write is blocked by the `refunded` row, and that used to
  become `refund_in_progress`. A reject moves no money, so only a blocked *review* is
  `refund_in_progress` now; the reject keeps its real reason.
- **Live default for Gemini: `gemini-3.5-flash-lite`.** `gemini-3.8-flash` returned 503 (high
  demand) or took ~55 s per parse; flash-lite parsed in ~1.3 s and replied in ~0.5 s.
- **`--rpm` for free-tier quotas.** Gemini's free tier allows 15 requests/minute per model; an
  unpaced eval (2–3 LLM calls per ticket) got HTTP 429 on about a fifth of its tickets. The
  runner can space LLM calls (`--rpm 12`) and leaves the waiting out of latency. `LLMError`
  now carries the provider's HTTP status, so logs show 429 instead of a bare failure.

## Deploy
- **Render Blueprint** (`render.yaml`): the API runs the existing Dockerfile unchanged (a
  long-running server suits the LangGraph checkpointer and connection pools; serverless doesn't).
  Web is a static site with an SPA rewrite and the nginx security headers.
- **Service URLs are set explicitly.** `fromService … host` didn't reach the static site's build
  (the bundle fell back to localhost) and the CORS origin didn't match, so `render.yaml` names the
  two `onrender.com` URLs. Bare hosts still get `https://` if one is ever passed.
- **Admin key generated by Render**, never "change-me"; secrets are `sync: false` and entered
  in Render's dashboard, never committed or passed through chat.
- **Rate limit stays per connecting IP.** Behind Render's proxy that IP is the proxy, so the
  10/min limit is shared by all visitors. Trusting `X-Forwarded-For` would let anyone spoof it;
  a shared limit also keeps the agent under Gemini's 15 requests/minute free quota.
- **Payment link falls back to Shopify.** `order_payments` is filled by `seed.py` in the local
  database; a new deploy starts empty, so the first live refund hit `payment_not_found`. The
  fetch step now reads the `payment_intent` note attribute the store keeps on the order when the
  table has no row (only `pi_…` values), and caches it. History-based rules (frequent refunder)
  still count only refunds made through this deploy's database.
