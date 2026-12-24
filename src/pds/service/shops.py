import asyncio
import time
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

import yaml
from pydantic import BaseModel
from redis.asyncio import Redis

from pds.config import get_settings
from pds.domain import FetchRequest, FetchResult, Listing
from pds.extract.product_cards import card_products
from pds.extract.structured import ListedProduct, parse_html, product_listings
from pds.fetch.base import FetchClient
from pds.observability import get_logger
from pds.registry import domain_of

log = get_logger(__name__)

SHOPS_AT_ONCE = 24
SEARCH_BUDGET_S = 25.0
PER_SHOP_LIMIT = 10
BLOCKED_PAUSE_S = 6 * 3600
FAILED_PAUSE_S = 600


class Shop(BaseModel):
    domain: str
    search: str


class ShopResult(NamedTuple):
    domain: str
    listings: list[Listing]
    error: str | None


def load_shops(path: Path) -> list[Shop]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return [Shop.model_validate(item) for item in raw["shops"]]


@lru_cache
def get_shops() -> list[Shop]:
    return load_shops(get_settings().config_dir / "shops.yaml")


def _listing(item: ListedProduct, domain: str) -> Listing:
    offer = item.offer
    listing = Listing(
        title=item.name,
        url=item.url,
        domain=domain,
        shop=offer.shop if offer and offer.shop else domain,
        rating=item.rating,
        rating_count=item.rating_count,
        details=item.brand,
        image_url=item.image_url,
    )
    if offer is None:
        return listing
    return listing.model_copy(
        update={
            "price": offer.price,
            "currency": offer.currency,
            "availability": offer.availability,
            "condition": offer.condition,
        }
    )


def page_listings(page: FetchResult) -> list[Listing]:
    tree = parse_html(page.body) if page.ok else None
    if tree is None:
        return []
    items = product_listings(tree, page.final_url)
    if len(items) < 2:
        items = card_products(tree, page.final_url) or items
    return [_listing(item, domain_of(page.final_url)) for item in items]


class ShopSearch:
    def __init__(self, shops: Sequence[Shop], fetch: FetchClient, redis: Redis) -> None:
        self._shops = list(shops)
        self._fetch = fetch
        self._redis = redis
        self._slots = asyncio.Semaphore(SHOPS_AT_ONCE)

    @property
    def domains(self) -> set[str]:
        return {shop.domain for shop in self._shops}

    async def _one(self, shop: Shop, text: str, deadline: float) -> ShopResult:
        try:
            return await self._search_one(shop, text, deadline)
        except Exception as exc:
            log.warning("shop_search_failed", domain=shop.domain, error=f"{type(exc).__name__}: {exc}")
            return ShopResult(shop.domain, [], "failed")

    async def _search_one(self, shop: Shop, text: str, deadline: float) -> ShopResult:
        paused = f"shop:paused:{shop.domain}"
        async with self._slots:
            left = deadline - time.monotonic()
            if left <= 0:
                return ShopResult(shop.domain, [], "not reached in time")
            if await self._redis.exists(paused):
                return ShopResult(shop.domain, [], "paused after a refusal")
            url = shop.search.replace("{query}", quote(text))
            try:
                page = await asyncio.wait_for(
                    self._fetch.fetch(FetchRequest(url=url, max_level=1, public_only=True)), left
                )
            except TimeoutError:
                return ShopResult(shop.domain, [], "timeout")
            if not page.ok:
                await self._redis.set(paused, "1", ex=BLOCKED_PAUSE_S if page.blocked else FAILED_PAUSE_S)
                return ShopResult(shop.domain, [], page.error or page.block_reason or f"status {page.status}")
            listings = await asyncio.to_thread(page_listings, page)
        return ShopResult(shop.domain, listings[:PER_SHOP_LIMIT], None)

    async def search(self, text: str) -> list[ShopResult]:
        deadline = time.monotonic() + SEARCH_BUDGET_S
        return list(await asyncio.gather(*(self._one(shop, text, deadline) for shop in self._shops)))
