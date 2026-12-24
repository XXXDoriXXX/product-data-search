import json
import re
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import quote, urlencode, urlsplit

from pds.domain import (
    Availability,
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    Listing,
    OfferData,
    ReviewData,
    SearchHit,
    SpecItem,
)
from pds.extract.values import availability_from, image_address, parse_date, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, load_json

BASE_URL = "https://comfy.ua"
IMAGE_HOST = "https://cdn.comfy.ua"
SEARCH_API = "https://comfy.ua/api/searcher/v2/autosuggest"
STORE_ID = 5
CITY_ID = 506
SEARCH_LIMIT = 10
KEYWORD_PAGE = "https://comfy.ua/ua/search/"
KEYWORD_ATTRIBUTES = 3
STATE_MARKER = "window.__INITIAL_STATE__="
PRODUCT_PATH_RE = re.compile(r"^/(?:ua/)?[a-z0-9-]*\d[a-z0-9-]*\.html$")
NOT_NEW_PREFIXES = ("уцінка", "мікропошкодження", "уценка", "микроповреждение")
BUYBOX_STATE = {
    "available": Availability.IN_STOCK,
    "notify": Availability.OUT_OF_STOCK,
    "preorder": Availability.PREORDER,
    "pre_order": Availability.PREORDER,
}
JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}


def search_url(query: str) -> str:
    params = {
        "q": query,
        "limit": SEARCH_LIMIT,
        "storeId": STORE_ID,
        "cityId": CITY_ID,
        "types": "product,tap,category",
    }
    return f"{SEARCH_API}?{urlencode(params)}"


def keyword_url(query: str) -> str:
    return f"{KEYWORD_PAGE}?q={quote(query, safe='')}"


def product_url(path: str) -> str:
    return f"{BASE_URL}/ua/{path.lstrip('/')}"


def initial_state(body: str) -> dict[str, Any] | None:
    start = body.find(STATE_MARKER)
    if start < 0:
        return None
    try:
        state, _ = json.JSONDecoder().raw_decode(body, start + len(STATE_MARKER))
    except json.JSONDecodeError:
        return None
    return state if isinstance(state, dict) else None


def is_not_new(name: str) -> bool:
    return name.strip().lower().startswith(NOT_NEW_PREFIXES)


def parse_attributes(groups: list[dict[str, Any]]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    for group in groups:
        for attribute in group.get("attributes") or []:
            label = " ".join(str(attribute.get("label") or "").split())
            value = " ".join(str(attribute.get("value") or "").split())
            if not label or not value or value.startswith("http"):
                continue
            specs.append(
                SpecItem(
                    label=label,
                    value=value,
                    group=group.get("label") or None,
                    snippet=f"{label}: {value}"[:300],
                )
            )
    return specs


def buybox_offer(url: str, product: dict[str, Any], shop: str) -> OfferData | None:
    buybox = product.get("buybox") or {}
    offer = buybox.get("offer") or {}
    prices = offer.get("price") or product.get("prices") or {}
    price = parse_price(prices.get("specialPrice")) or parse_price(prices.get("price"))
    if price is None:
        return None
    state = str(buybox.get("state") or offer.get("availability") or "")
    return OfferData(
        price=price,
        currency="UAH",
        availability=BUYBOX_STATE.get(state) or availability_from(state or None),
        shop=shop,
        condition="used" if is_not_new(str(product.get("name") or "")) else "new",
        url=url,
        snippet=(
            f"price={prices.get('price')}; specialPrice={prices.get('specialPrice')}; state={state}; "
            f"merchant={offer.get('merchantPublicId')}"
        ),
    )


def parse_reviews(items: list[dict[str, Any]]) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    seen: set[str] = set()
    for item in items:
        review_id = str(item.get("reviewId") or "")
        if item.get("parentId") or (review_id and review_id in seen):
            continue
        seen.add(review_id)
        parts = [str(item.get("detail") or "").strip()]
        if item.get("advantages"):
            parts.append(f"Переваги: {str(item['advantages']).strip()}")
        if item.get("disadvantages"):
            parts.append(f"Недоліки: {str(item['disadvantages']).strip()}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        rating = item.get("productRating")
        reviews.append(
            ReviewData(
                text=text,
                rating=round(float(rating) / 20, 1) if rating else None,
                best_rating=5.0,
                published_at=parse_date(item.get("createdAt")),
            )
        )
    return reviews


def shop_name(state: dict[str, Any], product: dict[str, Any]) -> str:
    merchant = (state.get("merchant") or {}).get("currentMerchant") or {}
    public_id = ((product.get("buybox") or {}).get("offer") or {}).get("merchantPublicId")
    if merchant.get("name") and merchant.get("merchantPublicId") == public_id:
        return str(merchant["name"])
    return "Comfy" if public_id in (None, "comfy") else f"Продавець на Comfy ({public_id})"


def listing_items(state: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("catalogsearch", "categoryProducts"):
        items = ((state.get(key) or {}).get("list") or {}).get("items")
        if isinstance(items, list) and items:
            return [i for i in items if isinstance(i, dict)]
    return []


def listing_details(item: dict[str, Any]) -> str:
    facts = [
        f"{a['label']}: {a['value']}"
        for a in item.get("topAttributes") or []
        if a.get("label") and a.get("value")
    ][:KEYWORD_ATTRIBUTES]
    return "; ".join(facts)


def listing_rating(item: dict[str, Any]) -> tuple[float | None, int | None]:
    reviews = item.get("reviews") or {}
    if not reviews.get("rating") or not reviews.get("count"):
        return None, None
    return float(reviews["rating"]), int(reviews["count"])


def old_price(product: dict[str, Any], current: Decimal | None) -> Decimal | None:
    prices = ((product.get("buybox") or {}).get("offer") or {}).get("price") or product.get("prices") or {}
    regular = parse_price(prices.get("price"))
    return regular if current is not None and regular is not None and regular > current else None


def parse_listing(item: dict[str, Any]) -> Listing | None:
    name = " ".join(str(item.get("name") or "").split())
    path = item.get("urlPath") or item.get("url")
    if not name or not path:
        return None
    url = product_url(str(path))
    shop = shop_name({}, item)
    offer = buybox_offer(url, item, shop)
    price = offer.price if offer else None
    rating, rating_count = listing_rating(item)
    return Listing(
        title=name,
        url=url,
        domain="comfy.ua",
        shop=shop,
        price=price,
        old_price=old_price(item, price),
        rating=rating,
        rating_count=rating_count,
        availability=offer.availability if offer else Availability.UNKNOWN,
        condition="used" if is_not_new(name) else "new",
        details=listing_details(item),
        image_url=image_address(item.get("thumbnail"), IMAGE_HOST),
    )


def parse_state(url: str, state: dict[str, Any]) -> ExtractedRecord | None:
    product = (state.get("product") or {}).get("product")
    if not isinstance(product, dict) or not product.get("name"):
        return None
    title = str(product["name"])
    brand = (product.get("brand") or {}).get("name")
    breadcrumbs = [str(b["label"]) for b in product.get("breadcrumbs") or [] if b.get("label")]
    specs = parse_attributes(product.get("attributeGroups") or [])
    offer = buybox_offer(url, product, shop_name(state, product))
    review_state = state.get("reviews") or {}
    reviews = parse_reviews([*(review_state.get("reviews") or []), *(product.get("topReviews") or [])])
    summary = product.get("reviewsSummary") or {}
    rating = product.get("rating")
    return ExtractedRecord(
        url=url,
        domain="comfy.ua",
        extractor="adapter:comfy:json",
        title=title,
        brand=str(brand) if brand else None,
        model_strings=[str(product["model"])] if product.get("model") else [],
        gtins=[str(g) for g in product.get("barcodes") or [] if str(g).isdigit()],
        breadcrumbs=breadcrumbs,
        specs=specs,
        offers=[offer] if offer else [],
        reviews=reviews,
        rating_value=float(rating) if rating else None,
        rating_count=int(summary["ratingReviewQty"]) if summary.get("ratingReviewQty") else None,
        page_text=" ".join([title, *breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]),
    )


class ComfyAdapter(SiteAdapter):
    domain = "comfy.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset(
        {Intent.SPECS, Intent.OFFERS, Intent.REVIEWS, Intent.ALL}
    )
    supports_keywords: ClassVar[bool] = True

    def is_product_url(self, url: str) -> bool:
        return PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    def product_request(self, url: str) -> FetchRequest:
        return FetchRequest(url=url, max_level=1)

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        result = await fetch.fetch(
            FetchRequest(url=search_url(model.core), headers=JSON_HEADERS, max_level=1)
        )
        payload = load_json(result.body) if result.ok else None
        products = payload.get("products") if isinstance(payload, dict) else None
        hits: list[SearchHit] = []
        for rank, item in enumerate(products or [], start=1):
            name = str(item.get("name") or "")
            path = item.get("urlPath") or item.get("url")
            if not path or not self.mentions(model, name):
                continue
            prices = ((item.get("buybox") or {}).get("offer") or {}).get("price") or item.get("prices") or {}
            hits.append(
                self.hit(
                    url=product_url(str(path)),
                    title=name,
                    rank=rank,
                    price=prices.get("specialPrice") or prices.get("price"),
                )
            )
        return hits[:SEARCH_LIMIT]

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        page = await fetch.fetch(FetchRequest(url=keyword_url(text), max_level=1))
        state = initial_state(page.body) if page.ok else None
        items = listing_items(state) if state else []
        if not items:
            result = await fetch.fetch(FetchRequest(url=search_url(text), headers=JSON_HEADERS, max_level=1))
            payload = load_json(result.body) if result.ok else None
            products = payload.get("products") if isinstance(payload, dict) else None
            items = [i for i in products or [] if isinstance(i, dict)]
        listings = [listing for item in items if (listing := parse_listing(item)) is not None]
        return listings[:limit]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        state = initial_state(page.body) if page.ok else None
        record = parse_state(url, state) if state else None
        if record is None:
            return await super().extract(url, page, fetch)
        return record


ADAPTER = ComfyAdapter()
