"""Seed ~50 test orders in Stripe (test mode), Shopify (dev store) and Postgres.

Idempotent: orders are tagged `seed:<key>` in Shopify and skipped on re-runs. Ends by fetching
every order back through the real client, running `check_policy`, and printing a summary table.

    uv run python scripts/seed.py
"""

import asyncio
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import stripe
from psycopg import AsyncConnection

from agent.policy import PolicyConfig, Reason, RefundRequest, check_policy
from agent.tools import stripe_client
from agent.tools.shopify import (
    DELIVERED_AT_KEY,
    DELIVERED_AT_NAMESPACE,
    ShopifyClient,
    ShopifyError,
    order_number,
)
from db import repo
from settings import Settings

SHIPPING = 5_000  # ₹50 flat
SEED_TAG = "seed"
RATE_LIMIT_WAIT_S = 15
RATE_LIMIT_ATTEMPTS = 8


@dataclass(frozen=True)
class Product:
    title: str
    product_type: str
    price: int  # minor units


CATALOG: dict[str, Product] = {
    "socks": Product("Ankle Socks (3 pack)", "apparel", 19_900),
    "mug": Product("Ceramic Mug", "home", 34_900),
    "tee": Product("Cotton T-shirt", "apparel", 49_900),
    "case": Product("Phone Case", "accessories", 64_900),
    "lamp": Product("Desk Lamp", "home", 79_900),
    "earbuds": Product("Wired Earbuds", "electronics", 99_900),
    "backpack": Product("Canvas Backpack", "bags", 119_900),
    "shoes": Product("Running Shoes", "footwear", 149_900),
    "jacket": Product("Rain Jacket", "apparel", 179_900),
    "speaker": Product("Bluetooth Speaker", "electronics", 250_000),
    "watch": Product("Smart Watch", "electronics", 499_900),
    "headphones": Product("Noise-cancelling Headphones", "electronics", 750_000),
    "tablet": Product("10-inch Tablet", "electronics", 1_200_000),
    "phone": Product("Budget Smartphone", "electronics", 1_500_000),
    "giftcard": Product("Store Gift Card", "gift_card", 100_000),
    "clearance": Product("Clearance Hoodie (final sale)", "final_sale", 89_900),
    "mangoes": Product("Alphonso Mangoes 1kg", "perishable", 59_900),
}


@dataclass(frozen=True)
class Scenario:
    key: str
    email: str
    items: tuple[tuple[str, int], ...]  # (product key, quantity)
    reason: Reason  # the reason the summary check (and later the eval) uses
    expected_rule: str
    delivered_days_ago: int | None = 5
    paid: bool = True
    cancelled: bool = False
    discount: int = 0
    prior_full_refund: bool = False

    @property
    def total(self) -> int:
        lines = sum(CATALOG[p].price * qty for p, qty in self.items)
        return lines - self.discount + SHIPPING


def _email(key: str) -> str:
    return f"{key}@example.com"


def scenarios() -> list[Scenario]:
    reasons: tuple[Reason, ...] = ("damaged", "wrong_item", "changed_mind", "other")
    normal_items = [
        (("socks", 1),), (("mug", 1),), (("tee", 1),), (("case", 1),), (("lamp", 1),),
        (("earbuds", 1),), (("backpack", 1),), (("shoes", 1),), (("jacket", 1),),
        (("socks", 2),), (("mug", 2),), (("tee", 2),), (("case", 2),), (("lamp", 2),),
        (("socks", 1), ("mug", 1)), (("tee", 1), ("case", 1)), (("socks", 1), ("tee", 1)),
        (("mug", 1), ("lamp", 1)), (("earbuds", 1), ("socks", 1)), (("case", 1), ("lamp", 1)),
        (("tee", 3),), (("socks", 3),), (("mug", 1), ("tee", 1)), (("lamp", 1),), (("shoes", 1),),
    ]  # fmt: skip
    out = [
        Scenario(
            key=f"normal-{i:02d}",
            email=_email(f"normal{i:02d}"),
            items=items,
            reason=reasons[i % len(reasons)],
            expected_rule="all_rules_passed",
            delivered_days_ago=1 + i % 25,
            discount=10_000 if i % 8 == 0 else 0,
        )
        for i, items in enumerate(normal_items, start=1)
    ]
    out += [
        Scenario(f"high-{i}", _email(f"high{i}"), ((p, 1),), "damaged", "over_limit", 3 + i)
        for i, p in enumerate(["speaker", "watch", "headphones", "tablet", "phone"], start=1)
    ]
    out += [
        Scenario(f"old-{i}", _email(f"old{i}"), ((p, 1),), "damaged", "outside_window", days)
        for i, (p, days) in enumerate([("tee", 31), ("lamp", 35), ("mug", 45), ("shoes", 55)], 1)
    ]
    out += [
        Scenario(f"nonref-{i}", _email(f"nonref{i}"), ((p, 1),), "changed_mind", "non_refundable")
        for i, p in enumerate(["giftcard", "clearance", "mangoes"], start=1)
    ]
    out += [
        Scenario(f"mixed-{i}", _email(f"mixed{i}"), ((a, 1), (b, 1)), "changed_mind",
                 "all_rules_passed")
        for i, (a, b) in enumerate([("tee", "giftcard"), ("lamp", "clearance"), ("mug", "mangoes")],
                                   start=1)
    ]  # fmt: skip
    repeat = _email("repeat")
    out += [
        Scenario("repeat-prior-1", repeat, (("tee", 1),), "damaged", "already_refunded", 12,
                 prior_full_refund=True),
        Scenario("repeat-prior-2", repeat, (("mug", 1),), "damaged", "already_refunded", 8,
                 prior_full_refund=True),
        Scenario("repeat-new", repeat, (("case", 1),), "damaged", "frequent_refunder", 2),
        Scenario("refunded-1", _email("refunded1"), (("lamp", 1),), "damaged",
                 "already_refunded", 6, prior_full_refund=True),
        Scenario("refunded-2", _email("refunded2"), (("shoes", 1),), "wrong_item",
                 "already_refunded", 9, prior_full_refund=True),
        Scenario("unpaid-1", _email("unpaid1"), (("tee", 1),), "damaged", "not_paid", None,
                 paid=False),
        Scenario("cancelled-1", _email("cancelled1"), (("mug", 1),), "changed_mind", "not_paid",
                 None, cancelled=True),
        Scenario("unfulfilled-1", _email("unfulfilled1"), (("case", 1),), "damaged",
                 "not_delivered_yet", None),
        Scenario("unfulfilled-2", _email("unfulfilled2"), (("lamp", 1),), "not_delivered",
                 "delivery_dispute", None),
    ]  # fmt: skip
    return out


def money(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def order_payload(
    sc: Scenario, variant_ids: dict[str, int], payment_intent: str, now: datetime
) -> dict[str, Any]:
    order: dict[str, Any] = {
        "email": sc.email,
        "financial_status": "paid" if sc.paid else "pending",
        "line_items": [{"variant_id": variant_ids[p], "quantity": q} for p, q in sc.items],
        "shipping_lines": [{"title": "Standard", "code": "STD", "price": money(SHIPPING)}],
        "tags": f"{SEED_TAG}, {SEED_TAG}:{sc.key}",
        "note_attributes": [{"name": "payment_intent", "value": payment_intent}],
        "send_receipt": False,
        "send_fulfillment_receipt": False,
        "inventory_behaviour": "bypass",
    }
    if sc.paid:
        order["transactions"] = [
            {
                "kind": "sale",
                "status": "success",
                "amount": money(sc.total),
                "gateway": "stripe-test",
                "authorization": payment_intent,
            }
        ]
    if sc.discount:
        order["discount_codes"] = [
            {"code": "SEED100", "amount": money(sc.discount), "type": "fixed_amount"}
        ]
    if sc.delivered_days_ago is not None:
        delivered = now - timedelta(days=sc.delivered_days_ago)
        order["metafields"] = [
            {
                "namespace": DELIVERED_AT_NAMESPACE,
                "key": DELIVERED_AT_KEY,
                "type": "date_time",
                "value": delivered.isoformat(timespec="seconds"),
            }
        ]
    return {"order": order}


# --- Shopify ----------------------------------------------------------------------------------


async def shopify(shop: ShopifyClient, method: str, path: str, **kw: Any) -> dict[str, Any]:
    """Shopify call that waits out rate limits (dev stores cap order creation per minute)."""
    for attempt in range(RATE_LIMIT_ATTEMPTS):
        try:
            return await shop.request(method, path, **kw)
        except ShopifyError as exc:
            if exc.status != 429 or attempt == RATE_LIMIT_ATTEMPTS - 1:
                raise
            print(f"  rate limited on {path}, waiting {RATE_LIMIT_WAIT_S}s", file=sys.stderr)
            await asyncio.sleep(RATE_LIMIT_WAIT_S)
    raise AssertionError("unreachable")


async def ensure_products(shop: ShopifyClient) -> dict[str, int]:
    """Product key -> variant id, creating missing seed products (handle `seed-<key>`)."""
    handles = ",".join(f"seed-{k}" for k in CATALOG)
    data = await shopify(
        shop, "GET", "products.json",
        params={"handle": handles, "fields": "id,handle,variants", "limit": 250},
    )  # fmt: skip
    variants = {p["handle"].removeprefix("seed-"): p["variants"][0]["id"] for p in data["products"]}
    for key, product in CATALOG.items():
        if key in variants:
            continue
        created = await shopify(
            shop,
            "POST",
            "products.json",
            json={
                "product": {
                    "title": product.title,
                    "handle": f"seed-{key}",
                    "product_type": product.product_type,
                    "status": "active",
                    "tags": SEED_TAG,
                    "variants": [{"price": money(product.price), "requires_shipping": True}],
                }
            },
        )
        variants[key] = created["product"]["variants"][0]["id"]
        print(f"  created product {product.title}")
    return variants


async def existing_seed_orders(shop: ShopifyClient) -> dict[str, tuple[int, str, str]]:
    """Seed key -> (Shopify id, order number, payment intent), paging with since_id."""
    found: dict[str, tuple[int, str, str]] = {}
    since_id = 0
    while True:
        data = await shopify(
            shop, "GET", "orders.json",
            params={"status": "any", "limit": 250, "since_id": since_id,
                    "fields": "id,name,tags,note_attributes"},
        )  # fmt: skip
        orders = data["orders"]
        for o in orders:
            tags = [t.strip() for t in (o.get("tags") or "").split(",")]
            keys = [t.removeprefix(f"{SEED_TAG}:") for t in tags if t.startswith(f"{SEED_TAG}:")]
            notes = {n["name"]: n["value"] for n in o.get("note_attributes") or []}
            if keys and "payment_intent" in notes:
                found[keys[0]] = (o["id"], order_number(o["name"]), notes["payment_intent"])
        if len(orders) < 250:
            return found
        since_id = orders[-1]["id"]


async def fulfill_as_delivered(shop: ShopifyClient, shopify_id: int, number: str) -> None:
    """Cosmetic (dashboard realism): the agent reads delivered_at from the metafield."""
    fos = await shopify(shop, "GET", f"orders/{shopify_id}/fulfillment_orders.json")
    open_ids = [fo["id"] for fo in fos["fulfillment_orders"] if fo["status"] == "open"]
    if not open_ids:
        return
    created = await shopify(
        shop,
        "POST",
        "fulfillments.json",
        json={
            "fulfillment": {
                "line_items_by_fulfillment_order": [{"fulfillment_order_id": i} for i in open_ids],
                "notify_customer": False,
                "tracking_info": {"company": "Delhivery", "number": f"SEED{number}"},
            }
        },
    )
    fulfillment_id = created["fulfillment"]["id"]
    await shopify(
        shop,
        "POST",
        f"orders/{shopify_id}/fulfillments/{fulfillment_id}/events.json",
        json={"event": {"status": "delivered"}},
    )


# --- Stripe -----------------------------------------------------------------------------------


async def create_payment_intent(client: stripe.StripeClient, sc: Scenario, currency: str) -> str:
    intent = await client.v1.payment_intents.create_async(
        params={
            "amount": sc.total,
            "currency": currency,
            "payment_method": "pm_card_visa",
            "allowed_payment_method_types": ["card"],
            "confirm": sc.paid,
            "description": f"Refund agent seed order {sc.key}",
            "metadata": {"seed_key": sc.key},
        },
        options={"idempotency_key": f"seed-pi-{sc.key}"},
    )
    return intent.id


# --- orchestration ----------------------------------------------------------------------------


async def create_order(
    shop: ShopifyClient,
    client: stripe.StripeClient,
    sc: Scenario,
    variants: dict[str, int],
    currency: str,
    now: datetime,
) -> tuple[str, str]:
    payment_intent = await create_payment_intent(client, sc, currency)
    created = await shopify(
        shop, "POST", "orders.json", json=order_payload(sc, variants, payment_intent, now)
    )
    shopify_id = created["order"]["id"]
    number = order_number(created["order"]["name"])
    if sc.delivered_days_ago is not None:
        try:
            await fulfill_as_delivered(shop, shopify_id, number)
        except ShopifyError as exc:
            print(f"  #{number}: fulfillment skipped ({exc})", file=sys.stderr)
    if sc.cancelled:
        await shopify(shop, "POST", f"orders/{shopify_id}/cancel.json", json={})
    print(f"  created #{number} ({sc.key})")
    return number, payment_intent


async def ensure_prior_refund(
    conn: AsyncConnection[Any],
    client: stripe.StripeClient,
    sc: Scenario,
    number: str,
    payment_intent: str,
    currency: str,
) -> None:
    if await repo.refunded_amount(conn, number) > 0:
        return
    refund = await stripe_client.create_refund(
        client, payment_intent, sc.total, number, "seed_prior_refund"
    )
    await repo.upsert_refund(
        conn,
        repo.RefundRow(
            order_id=number,
            customer_email=sc.email,
            amount_cents=refund.amount,
            currency=currency,
            status="refunded",
            thread_id=f"seed-{sc.key}",
            reason_category=sc.reason,
            decision_rule="seed_prior_refund",
            stripe_refund_id=refund.id,
        ),
    )


@dataclass(frozen=True)
class Row:
    sc: Scenario
    number: str
    outcome: str
    rule: str
    amount: int

    @property
    def ok(self) -> bool:
        return self.rule == self.sc.expected_rule


async def check(
    shop: ShopifyClient,
    conn: AsyncConnection[Any],
    client: stripe.StripeClient,
    cfg: PolicyConfig,
    sc: Scenario,
    number: str,
    payment_intent: str,
    now: datetime,
) -> Row:
    """Fetch the order back through the real client and run the real policy on it."""
    order = await shop.get_order(number)
    history = await repo.count_recent_refunds(conn, sc.email)
    stripe_refunded = stripe_client.refunded_total(
        await stripe_client.get_refunds(client, payment_intent)
    )
    prior = max(await repo.refunded_amount(conn, number), stripe_refunded)
    req = RefundRequest(email=sc.email, reason=sc.reason)
    decision = check_policy(order, req, history, prior, cfg, now)
    return Row(sc, number, decision.outcome, decision.rule, decision.amount)


def print_table(rows: list[Row], currency: str) -> None:
    header = f"{'key':<16}{'order':>7}  {'total':>10}  {'reason':<13}{'expected':<19}{'got':<26}"
    print("\n" + header + f"{'amount':>10}")
    print("-" * (len(header) + 10))
    for r in rows:
        got = f"{r.outcome}/{r.rule}"
        mark = "" if r.ok else "  <-- MISMATCH"
        print(
            f"{r.sc.key:<16}{'#' + r.number:>7}  {money(r.sc.total):>10}  {r.sc.reason:<13}"
            f"{r.sc.expected_rule:<19}{got:<26}{money(r.amount):>10}{mark}"
        )
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.rule] = counts.get(r.rule, 0) + 1
    print(f"\n{len(rows)} orders ({currency.upper()}); by rule: " + ", ".join(
        f"{rule}={n}" for rule, n in sorted(counts.items())
    ))  # fmt: skip


async def main() -> int:
    settings = Settings()  # values come from the environment
    token = settings.shopify_token
    secret = settings.shopify_client_secret
    shop = ShopifyClient(
        settings.shopify_store,
        settings.shopify_api_version,
        token=token.get_secret_value() if token else None,
        client_id=settings.shopify_client_id,
        client_secret=secret.get_secret_value() if secret else None,
    )
    client = stripe_client.make_client(settings.stripe_secret_key.get_secret_value())
    now = datetime.now(UTC)
    currency = settings.currency.lower()
    try:
        async with await AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
            await repo.apply_schema(conn)
            cfg = PolicyConfig.from_mapping(await repo.load_policy_config(conn))
            shop_info = await shopify(shop, "GET", "shop.json", params={"fields": "currency"})
            if shop_info["shop"]["currency"].lower() != currency:
                print(
                    f"warning: store currency {shop_info['shop']['currency']} != CURRENCY "
                    f"{currency}; amounts are still consistent minor units",
                    file=sys.stderr,
                )
            print("products…")
            variants = await ensure_products(shop)
            existing = await existing_seed_orders(shop)
            print(f"orders… ({len(existing)} already seeded)")
            placed: list[tuple[Scenario, str, str]] = []
            for sc in scenarios():
                if sc.key in existing:
                    _, number, payment_intent = existing[sc.key]
                else:
                    number, payment_intent = await create_order(
                        shop, client, sc, variants, currency, now
                    )
                await repo.upsert_order_payment(conn, number, payment_intent)
                if sc.prior_full_refund:
                    await ensure_prior_refund(conn, client, sc, number, payment_intent, currency)
                placed.append((sc, number, payment_intent))
            print("checking every order against the policy…")
            rows = [
                await check(shop, conn, client, cfg, sc, number, pi, now)
                for sc, number, pi in placed
            ]
    finally:
        await shop.aclose()
    print_table(rows, currency)
    mismatches = [r for r in rows if not r.ok]
    if mismatches:
        print(f"{len(mismatches)} mismatch(es)", file=sys.stderr)
        return 1
    return 0


def run() -> int:
    try:
        return asyncio.run(main())
    except ShopifyError as exc:
        print(f"Shopify error: {exc}. Check SHOPIFY_STORE, the token/client credentials and "
              "app scopes (see README).", file=sys.stderr)  # fmt: skip
    except stripe.StripeError as exc:
        print(f"Stripe error: {exc.user_message or type(exc).__name__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(run())
