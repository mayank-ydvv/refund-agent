"""Async Shopify Admin REST client: look up an order by its number and map it to `Order`."""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

import httpx

from agent.policy import LineItem, Order
from settings import Settings

TIMEOUT_S = 10.0
MAX_RETRIES = 2
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
TOKEN_REFRESH_MARGIN_S = 60
DELIVERED_AT_NAMESPACE = "refund_agent"
DELIVERED_AT_KEY = "delivered_at"
ORDER_FIELDS = (
    "id,name,email,customer,financial_status,cancelled_at,line_items,shipping_lines,fulfillments"
)


class ShopifyError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class OrderNotFound(ShopifyError):
    pass


def to_cents(amount: str | int) -> int:
    """Shopify money string ("199.00") to integer minor units, exactly; no floats."""
    value = Decimal(str(amount)) * 100
    if value != value.to_integral_value():
        raise ValueError(f"amount has more than 2 decimals: {amount}")
    return int(value)


def order_number(raw_name: str) -> str:
    return raw_name.strip().lstrip("#")


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _discount(allocations: list[Mapping[str, Any]]) -> int:
    return sum(to_cents(a["amount"]) for a in allocations)


def _delivered_from_fulfillments(fulfillments: list[Mapping[str, Any]]) -> datetime | None:
    delivered = [
        dt
        for f in fulfillments
        if f.get("shipment_status") == "delivered" and (dt := _parse_dt(f.get("updated_at")))
    ]
    return max(delivered, default=None)


def map_order(
    raw: Mapping[str, Any],
    product_types: Mapping[int, str],
    delivered_at: datetime | None,
) -> Order:
    """Shopify order JSON -> clean `Order`. `delivered_at` (from metafield) wins if set."""
    customer = raw.get("customer") or {}
    items = tuple(
        LineItem(
            product_type="gift_card"
            if li.get("gift_card")
            else product_types.get(li.get("product_id") or 0, ""),
            price=to_cents(li["price"]),
            quantity=int(li["quantity"]),
            discount=_discount(li.get("discount_allocations", [])),
        )
        for li in raw.get("line_items", [])
    )
    shipping = sum(
        max(to_cents(s["price"]) - _discount(s.get("discount_allocations", [])), 0)
        for s in raw.get("shipping_lines", [])
    )
    return Order(
        order_id=order_number(raw["name"]),
        email=raw.get("email") or customer.get("email") or "",
        financial_status=raw.get("financial_status") or "",
        cancelled_at=_parse_dt(raw.get("cancelled_at")),
        delivered_at=delivered_at or _delivered_from_fulfillments(raw.get("fulfillments", [])),
        line_items=items,
        shipping=shipping,
    )


class ShopifyClient:
    def __init__(
        self,
        store: str,
        api_version: str,
        *,
        token: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        http: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not token and not (client_id and client_secret):
            raise ValueError("Shopify needs a token or client credentials")
        self._store = store
        self._base = f"https://{store}/admin/api/{api_version}"
        self._static_token = token
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = http or httpx.AsyncClient(timeout=TIMEOUT_S)
        self._sleep = sleep
        self._token: str | None = None
        self._token_expires = 0.0

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _access_token(self) -> str:
        if self._static_token:
            return self._static_token
        if self._token and time.monotonic() < self._token_expires:
            return self._token
        resp = await self._send(
            "POST",
            f"https://{self._store}/admin/oauth/access_token",
            data={
                "grant_type": "client_credentials",
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        if resp.status_code != 200:
            raise ShopifyError(f"token request failed: HTTP {resp.status_code}", resp.status_code)
        body = resp.json()
        self._token = str(body["access_token"])
        self._token_expires = time.monotonic() + int(body["expires_in"]) - TOKEN_REFRESH_MARGIN_S
        return self._token

    async def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """At most MAX_RETRIES retries with backoff. Writes retry only on 429 (not processed)."""
        for attempt in range(MAX_RETRIES + 1):
            last = attempt == MAX_RETRIES
            try:
                resp = await self._http.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if last or method != "GET":
                    raise ShopifyError(
                        f"{method} {url.split('?')[0]}: {type(exc).__name__}"
                    ) from exc
                await self._sleep(2**attempt)
                continue
            retryable = resp.status_code == 429 or (
                method == "GET" and resp.status_code in RETRYABLE_STATUS
            )
            if not retryable or last:
                return resp
            await self._sleep(float(resp.headers.get("Retry-After", 2**attempt)))
        raise AssertionError("unreachable")

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Admin API call; returns the JSON body or raises ShopifyError on a non-2xx status."""
        headers = {"X-Shopify-Access-Token": await self._access_token()}
        resp = await self._send(
            method, f"{self._base}/{path}", params=params, json=json, headers=headers
        )
        if resp.status_code == 404:
            raise OrderNotFound(f"{method} {path}: HTTP 404", status=404)
        if resp.status_code >= 400:
            raise ShopifyError(f"{method} {path}: HTTP {resp.status_code}", resp.status_code)
        body: dict[str, Any] = resp.json() if resp.content else {}
        return body

    async def get_order(self, number: str) -> Order:
        """Look up by order number (#1043) -> `Order`. Three requests, two of them concurrent."""
        number = order_number(number)
        data = await self.request(
            "GET",
            "orders.json",
            params={"name": f"#{number}", "status": "any", "limit": 5, "fields": ORDER_FIELDS},
        )
        matches = [o for o in data.get("orders", []) if order_number(o["name"]) == number]
        if not matches:
            raise OrderNotFound(number)
        raw = matches[0]
        product_ids = sorted({li["product_id"] for li in raw["line_items"] if li.get("product_id")})
        product_types, delivered_at = await asyncio.gather(
            self._product_types(product_ids), self._delivered_at(raw["id"])
        )
        return map_order(raw, product_types, delivered_at)

    async def payment_reference(self, number: str) -> str | None:
        """The Stripe PaymentIntent the store recorded on the order (note attribute
        `payment_intent`), or None. Used when our own `order_payments` table has no row."""
        number = order_number(number)
        data = await self.request(
            "GET",
            "orders.json",
            params={
                "name": f"#{number}",
                "status": "any",
                "limit": 5,
                "fields": "name,note_attributes",
            },
        )
        for raw in data.get("orders", []):
            if order_number(raw["name"]) != number:
                continue
            for attr in raw.get("note_attributes") or []:
                value = str(attr.get("value") or "")
                if attr.get("name") == "payment_intent" and value.startswith("pi_"):
                    return value
        return None

    async def _product_types(self, product_ids: list[int]) -> dict[int, str]:
        if not product_ids:
            return {}
        data = await self.request(
            "GET",
            "products.json",
            params={
                "ids": ",".join(map(str, product_ids)),
                "fields": "id,product_type",
                "limit": 250,
            },
        )
        return {p["id"]: p.get("product_type") or "" for p in data.get("products", [])}

    async def _delivered_at(self, shopify_order_id: int) -> datetime | None:
        data = await self.request(
            "GET",
            f"orders/{shopify_order_id}/metafields.json",
            params={"namespace": DELIVERED_AT_NAMESPACE, "key": DELIVERED_AT_KEY},
        )
        values = [
            m["value"] for m in data.get("metafields", []) if m.get("key") == DELIVERED_AT_KEY
        ]
        return _parse_dt(values[0]) if values else None


def make_shopify(settings: Settings) -> ShopifyClient:
    token = settings.shopify_token
    secret = settings.shopify_client_secret
    return ShopifyClient(
        settings.shopify_store,
        settings.shopify_api_version,
        token=token.get_secret_value() if token else None,
        client_id=settings.shopify_client_id,
        client_secret=secret.get_secret_value() if secret else None,
    )
