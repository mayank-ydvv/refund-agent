from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from agent.tools.shopify import (
    OrderNotFound,
    ShopifyClient,
    ShopifyError,
    map_order,
    to_cents,
)

STORE = "dev.myshopify.com"
BASE = f"https://{STORE}/admin/api/2026-10"
SHOPIFY_ID = 5550001


async def no_sleep(_: float) -> None:
    return None


def raw_order(**overrides: Any) -> dict[str, Any]:
    order: dict[str, Any] = {
        "id": SHOPIFY_ID,
        "name": "#1043",
        "email": "Asha@Example.com",
        "financial_status": "paid",
        "cancelled_at": None,
        "line_items": [
            {
                "product_id": 11,
                "price": "999.00",
                "quantity": 2,
                "gift_card": False,
                "discount_allocations": [{"amount": "100.00"}, {"amount": "50.50"}],
            },
            {"product_id": 12, "price": "500.00", "quantity": 1, "gift_card": True},
            {"product_id": None, "price": "49.99", "quantity": 1},
        ],
        "shipping_lines": [{"price": "80.00", "discount_allocations": [{"amount": "30.00"}]}],
        "fulfillments": [
            {"shipment_status": "in_transit", "updated_at": "2026-11-20T10:00:00+05:30"},
            {"shipment_status": "delivered", "updated_at": "2026-11-22T10:00:00+05:30"},
        ],
    }
    return {**order, **overrides}


def client(**kwargs: Any) -> ShopifyClient:
    return ShopifyClient(
        STORE, "2026-10", token=kwargs.pop("token", "shpat_test"), sleep=no_sleep, **kwargs
    )


def mock_lookup(
    router: respx.MockRouter, orders: list[dict[str, Any]], delivered: str | None = None
) -> None:
    router.get(f"{BASE}/orders.json").respond(json={"orders": orders})
    router.get(f"{BASE}/products.json").respond(
        json={"products": [{"id": 11, "product_type": "apparel"}, {"id": 12, "product_type": ""}]}
    )
    metafields = [{"key": "delivered_at", "value": delivered}] if delivered else []
    router.get(f"{BASE}/orders/{SHOPIFY_ID}/metafields.json").respond(
        json={"metafields": metafields}
    )


# --- money ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "cents"), [("199.00", 19_900), ("0.5", 50), ("1999", 199_900), (7, 700)]
)
def test_to_cents_is_exact(raw: str | int, cents: int) -> None:
    assert to_cents(raw) == cents


def test_to_cents_rejects_sub_cent_amounts() -> None:
    with pytest.raises(ValueError, match="2 decimals"):
        to_cents("199.005")


# --- mapping ----------------------------------------------------------------------------------


def test_map_order_lines_discounts_shipping_and_delivery() -> None:
    order = map_order(raw_order(), {11: "apparel", 12: "whatever"}, delivered_at=None)
    assert order.order_id == "1043"
    assert order.email == "Asha@Example.com"
    assert [(i.product_type, i.price, i.quantity, i.discount) for i in order.line_items] == [
        ("apparel", 99_900, 2, 15_050),
        ("gift_card", 50_000, 1, 0),
        ("", 4_999, 1, 0),
    ]
    assert order.shipping == 5_000
    assert order.delivered_at == datetime(2026, 11, 22, 4, 30, tzinfo=UTC)


def test_map_order_metafield_delivery_wins_and_customer_email_fallback() -> None:
    meta = datetime(2026, 10, 1, tzinfo=UTC)
    raw = raw_order(
        email=None, customer={"email": "c@example.com"}, cancelled_at="2026-11-01T00:00:00Z"
    )
    order = map_order(raw, {}, delivered_at=meta)
    assert order.delivered_at == meta
    assert order.email == "c@example.com"
    assert order.cancelled_at == datetime(2026, 11, 1, tzinfo=UTC)


def test_map_order_without_delivered_fulfillment_has_no_delivery() -> None:
    order = map_order(raw_order(fulfillments=[]), {}, delivered_at=None)
    assert order.delivered_at is None


# --- get_order --------------------------------------------------------------------------------


@respx.mock
async def test_get_order_by_number_uses_three_calls() -> None:
    mock_lookup(respx.mock, [raw_order()], delivered="2026-11-25T09:00:00+00:00")
    order = await client().get_order("#1043")
    assert order.order_id == "1043"
    assert order.line_items[0].product_type == "apparel"
    assert order.delivered_at == datetime(2026, 11, 25, 9, tzinfo=UTC)
    lookup = respx.mock.calls[0].request
    assert lookup.url.params["name"] == "#1043"
    assert lookup.url.params["status"] == "any"
    assert lookup.headers["X-Shopify-Access-Token"] == "shpat_test"
    assert respx.mock.calls.call_count == 3


@respx.mock
async def test_get_order_ignores_partial_name_matches() -> None:
    mock_lookup(respx.mock, [raw_order(name="#10430")])
    with pytest.raises(OrderNotFound):
        await client().get_order("1043")


@respx.mock
async def test_get_order_not_found() -> None:
    respx.get(f"{BASE}/orders.json").respond(json={"orders": []})
    with pytest.raises(OrderNotFound):
        await client().get_order("9999")


@respx.mock
async def test_order_without_products_skips_product_call() -> None:
    raw = raw_order(line_items=[{"product_id": None, "price": "10.00", "quantity": 1}])
    respx.get(f"{BASE}/orders.json").respond(json={"orders": [raw]})
    respx.get(f"{BASE}/orders/{SHOPIFY_ID}/metafields.json").respond(json={"metafields": []})
    order = await client().get_order("1043")
    assert order.line_items[0].price == 1_000
    assert respx.mock.calls.call_count == 2


# --- retries ----------------------------------------------------------------------------------


@respx.mock
async def test_get_retries_429_then_succeeds_honouring_retry_after() -> None:
    sleeps: list[float] = []

    async def record(seconds: float) -> None:
        sleeps.append(seconds)

    respx.get(f"{BASE}/orders.json").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1.5"}),
            httpx.Response(503),
            httpx.Response(200, json={"orders": []}),
        ]
    )
    c = ShopifyClient(STORE, "2026-10", token="t", sleep=record)
    assert await c.request("GET", "orders.json") == {"orders": []}
    assert sleeps == [1.5, 2.0]


@respx.mock
async def test_get_gives_up_after_two_retries() -> None:
    route = respx.get(f"{BASE}/orders.json").respond(500)
    with pytest.raises(ShopifyError, match="HTTP 500"):
        await client().request("GET", "orders.json")
    assert route.call_count == 3


@respx.mock
async def test_get_timeouts_retry_then_raise() -> None:
    route = respx.get(f"{BASE}/orders.json").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ShopifyError, match="ReadTimeout"):
        await client().request("GET", "orders.json")
    assert route.call_count == 3


@respx.mock
async def test_writes_never_retry_on_timeout_or_5xx() -> None:
    timeout = respx.post(f"{BASE}/orders.json").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ShopifyError):
        await client().request("POST", "orders.json", json={"order": {}})
    assert timeout.call_count == 1
    respx.post(f"{BASE}/products.json").respond(502)
    with pytest.raises(ShopifyError, match="HTTP 502"):
        await client().request("POST", "products.json", json={})
    assert respx.mock.calls.call_count == 2


@respx.mock
async def test_writes_retry_on_429() -> None:
    route = respx.post(f"{BASE}/orders.json").mock(
        side_effect=[httpx.Response(429), httpx.Response(201, json={"order": {"id": 1}})]
    )
    assert await client().request("POST", "orders.json", json={}) == {"order": {"id": 1}}
    assert route.call_count == 2


# --- auth -------------------------------------------------------------------------------------


@respx.mock
async def test_client_credentials_token_is_fetched_once_and_cached() -> None:
    token_route = respx.post(f"https://{STORE}/admin/oauth/access_token").respond(
        json={"access_token": "fresh-token", "scope": "read_orders", "expires_in": 86399}
    )
    orders = respx.get(f"{BASE}/orders.json").respond(json={"orders": []})
    c = ShopifyClient(STORE, "2026-10", client_id="id", client_secret="secret", sleep=no_sleep)
    await c.request("GET", "orders.json")
    await c.request("GET", "orders.json")
    assert token_route.call_count == 1
    assert b"grant_type=client_credentials" in token_route.calls[0].request.content
    assert orders.calls[1].request.headers["X-Shopify-Access-Token"] == "fresh-token"


@respx.mock
async def test_client_credentials_failure_raises() -> None:
    respx.post(f"https://{STORE}/admin/oauth/access_token").respond(401)
    c = ShopifyClient(STORE, "2026-10", client_id="id", client_secret="bad", sleep=no_sleep)
    with pytest.raises(ShopifyError, match="token request failed"):
        await c.request("GET", "orders.json")


def test_client_requires_some_auth() -> None:
    with pytest.raises(ValueError, match="token or client credentials"):
        ShopifyClient(STORE, "2026-10")


@respx.mock
async def test_payment_reference_reads_the_note_attribute() -> None:
    notes = [{"name": "gift", "value": "no"}, {"name": "payment_intent", "value": "pi_abc"}]
    route = respx.get(f"{BASE}/orders.json").respond(
        json={
            "orders": [{"name": "#10430", "note_attributes": []}, raw_order(note_attributes=notes)]
        }
    )
    assert await client().payment_reference("1043") == "pi_abc"
    assert route.calls[0].request.url.params["fields"] == "name,note_attributes"


@respx.mock
async def test_payment_reference_ignores_values_that_are_not_payment_intents() -> None:
    notes = [{"name": "payment_intent", "value": "https://evil.example"}]
    respx.get(f"{BASE}/orders.json").respond(json={"orders": [raw_order(note_attributes=notes)]})
    assert await client().payment_reference("1043") is None
