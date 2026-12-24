import json
import re
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

from pds.domain import (
    Availability,
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    Listing,
    OfferData,
    PriceKind,
    ReviewData,
    SearchHit,
    SpecItem,
)
from pds.extract.values import image_address, parse_date, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId, find_model_in_text
from pds.sites.base import SiteAdapter, readable

BASE_URL = "https://prom.ua"
SEARCH_URL = "https://prom.ua/ua/search"
SEARCH_LIMIT = 10
BROWSER_LEVEL = 2
MIN_REAL_PRICE = 10
APOLLO_MARKER = "window.ApolloCacheState ="
SSR_SKIPPED_MARKER = "window._SSR_SKIPPED=true"
PRODUCT_PATH_RE = re.compile(r"^/(?:ua/)?p\d+(?:-[a-z0-9_-]*)?\.html$")
GTIN_RE = re.compile(r"^\d{8}$|^\d{12,14}$")
ACCESSORY_RE = re.compile(r"(?:^|\s)(?:для|до|под|for|сумісн\w*|совместим\w*)(?:\s|$)", re.I)
USED_RE = re.compile(r"вжив|б/у|б\.у\.|уцін|уцен|відновл|восстановл|refurb", re.I)
CONDITION_LABEL = "Стан"
PRESENCE = {
    "avail": Availability.IN_STOCK,
    "presence_for_sure": Availability.IN_STOCK,
    "not_avail": Availability.OUT_OF_STOCK,
    "order": Availability.ON_ORDER,
    "waiting": Availability.ON_ORDER,
}


def search_url(query: str) -> str:
    return f"{SEARCH_URL}?search_term={quote(query, safe='')}"


def product_url(product_id: object, url_text: object) -> str:
    return f"{BASE_URL}/ua/p{product_id}-{url_text}.html"


def ssr_skipped(body: str) -> bool:
    return SSR_SKIPPED_MARKER in body


def apollo_cache(body: str) -> dict[str, Any] | None:
    start = body.find(APOLLO_MARKER)
    if start < 0:
        return None
    brace = body.find("{", start + len(APOLLO_MARKER))
    if brace < 0:
        return None
    try:
        cache, _ = json.JSONDecoder().raw_decode(body, brace)
    except json.JSONDecodeError:
        return None
    return cache if isinstance(cache, dict) else None


def resolve(cache: dict[str, Any], value: Any, depth: int = 0) -> Any:
    if depth > 40:
        return None
    if isinstance(value, dict):
        if set(value) == {"__ref"}:
            return resolve(cache, cache.get(str(value["__ref"])), depth + 1)
        return {k: resolve(cache, v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(cache, v, depth + 1) for v in value]
    return value


def _fast_result(cache: dict[str, Any], query: str) -> dict[str, Any] | None:
    for key, value in (cache.get("_FAST_CACHE") or {}).items():
        if key.startswith(query) and isinstance(value, dict) and isinstance(value.get("result"), dict):
            result: dict[str, Any] = value["result"]
            return result
    return None


def _root_field(cache: dict[str, Any], prefix: str) -> Any:
    root = cache.get("ROOT_QUERY") or {}
    for key, value in root.items():
        if key.startswith(prefix):
            return resolve(cache, value)
    return None


def card_data(cache: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    result = _fast_result(cache, "ProductCardPageQuery")
    if result is not None:
        product = result.get("product")
        opinions = (result.get("productOpinionOnProductCardListing") or {}).get("opinions")
    else:
        product = _root_field(cache, "product(")
        opinions = (_root_field(cache, "productOpinionOnProductCardListing(") or {}).get("opinions")
    if not isinstance(product, dict) or not (product.get("nameForCatalog") or product.get("name")):
        return None, []
    return product, [o for o in opinions or [] if isinstance(o, dict)]


def listing_products(cache: dict[str, Any]) -> list[dict[str, Any]]:
    result = _fast_result(cache, "SearchListingQuery")
    listing = result.get("listing") if result is not None else _root_field(cache, "listing")
    page = listing.get("page") if isinstance(listing, dict) else None
    items = page.get("products") if isinstance(page, dict) else None
    return [
        item["product"]
        for item in items or []
        if isinstance(item, dict) and isinstance(item.get("product"), dict)
    ]


def _clean(value: object) -> str:
    return " ".join(str(value if value is not None else "").split())


def real_price(value: object) -> Any:
    price = parse_price(value)
    return price if price is not None and price >= MIN_REAL_PRICE else None


def is_accessory(model: ModelId, title: str) -> bool:
    matches = find_model_in_text(model, title)
    return bool(matches) and ACCESSORY_RE.search(title[: matches[0].start]) is not None


def parse_attributes(attributes: list[dict[str, Any]]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    for attribute in attributes:
        label = _clean(attribute.get("name"))
        values = [_clean(v.get("value")) for v in attribute.get("values") or [] if isinstance(v, dict)]
        value = ", ".join(v for v in values if v)
        if not label or not value:
            continue
        specs.append(
            SpecItem(
                label=label,
                value=value,
                group=_clean(attribute.get("group")) or None,
                snippet=f"{label}: {value}"[:300],
            )
        )
    return specs


def parse_opinions(opinions: list[dict[str, Any]]) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for opinion in opinions:
        parts = [_clean(opinion.get("title")), str(opinion.get("text") or "").strip()]
        if opinion.get("pros"):
            parts.append(f"Переваги: {str(opinion['pros']).strip()}")
        if opinion.get("cons"):
            parts.append(f"Недоліки: {str(opinion['cons']).strip()}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        rating = opinion.get("rating")
        reviews.append(
            ReviewData(
                text=text,
                rating=float(rating) if rating and not opinion.get("publishedWithoutRating") else None,
                best_rating=5.0,
                published_at=parse_date(opinion.get("dateCreated")),
            )
        )
    return reviews


def availability(product: dict[str, Any]) -> Availability:
    presence = product.get("presence") or {}
    known = PRESENCE.get(str(presence.get("presence") or ""))
    if known is not None:
        return known
    if presence.get("isAvailable"):
        return Availability.IN_STOCK
    if presence.get("isWait") or presence.get("isOrderable"):
        return Availability.ON_ORDER
    return Availability.UNKNOWN


def condition(title: str, specs: list[SpecItem]) -> str:
    stated = next((s.value for s in specs if s.label == CONDITION_LABEL), "")
    return "used" if USED_RE.search(stated) or USED_RE.search(title) else "new"


def _number(value: object) -> str:
    return _clean(value).removesuffix(".0")


def listing_details(product: dict[str, Any]) -> str:
    facts: list[str] = []
    for tier in product.get("wholesalePrices") or []:
        price = real_price(tier.get("price")) if isinstance(tier, dict) else None
        if price is not None and tier.get("minimumOrderQuantity"):
            facts.append(f"опт від {_number(tier['minimumOrderQuantity'])} шт: {_number(price)} грн")
            break
    presence = _clean((product.get("catalogPresence") or {}).get("title"))
    if presence:
        facts.append(presence)
    return "; ".join(facts)


def product_counters(product: dict[str, Any]) -> tuple[float | None, int | None]:
    counters = product.get("productOpinionCounters") or {}
    if not counters.get("count"):
        counters = (product.get("model") or {}).get("counters") or {}
    if not counters.get("rating") or not counters.get("count"):
        return None, None
    return float(counters["rating"]), int(counters["count"])


def seller_stats(product: dict[str, Any]) -> tuple[float | None, int | None]:
    stats = (product.get("company") or {}).get("opinionStats") or {}
    if not stats.get("opinionTotal") or stats.get("opinionPositivePercent") is None:
        return None, None
    return float(stats["opinionPositivePercent"]), int(stats["opinionTotal"])


def price_kind(product: dict[str, Any]) -> PriceKind:
    if "wholesale" in (product.get("sellingType") or {}):
        return PriceKind.WHOLESALE
    return PriceKind.FROM if product.get("priceFrom") else PriceKind.EXACT


def listing(product: dict[str, Any], title: str, url: str, fallback_shop: str) -> Listing:
    company = product.get("company") or {}
    price = real_price(product.get("discountedPrice") or product.get("price"))
    original = real_price(product.get("price"))
    rating, rating_count = product_counters(product)
    seller_percent, seller_reviews = seller_stats(product)
    return Listing(
        title=title,
        url=url,
        domain="prom.ua",
        shop=_clean(company.get("name")) or fallback_shop,
        price=price,
        currency=str(product.get("priceCurrency") or "UAH"),
        old_price=original if price is not None and original is not None and original > price else None,
        price_kind=price_kind(product),
        rating=rating,
        rating_count=rating_count,
        seller_positive_percent=seller_percent,
        seller_reviews=seller_reviews,
        availability=availability(product),
        condition=condition(title, []),
        city=_clean(company.get("regionName")) or None,
        details=listing_details(product),
        image_url=image_address(
            product.get("image640") or product.get("image400x400") or product.get("image")
        ),
    )


def parse_card(url: str, product: dict[str, Any], opinions: list[dict[str, Any]]) -> ExtractedRecord:
    title = _clean(product.get("nameForCatalog") or product.get("name"))
    breadcrumbs = [
        _clean(item.get("caption"))
        for item in (product.get("breadCrumbs") or {}).get("items") or []
        if isinstance(item, dict) and item.get("caption")
    ]
    specs = parse_attributes(product.get("attributes") or [])
    identifiers = product.get("identifiers") or {}
    mpn = _clean(identifiers.get("mpn"))
    gtin = _clean(identifiers.get("gtin"))
    company = product.get("company") or {}
    presence = product.get("presence") or {}
    offer = OfferData(
        price=real_price(product.get("discountedPrice") or product.get("price")),
        currency=str(product.get("priceCurrency") or "UAH"),
        availability=availability(product),
        shop=_clean(company.get("name")) or None,
        condition=condition(title, specs),
        url=url,
        snippet=(
            f"price={product.get('price')}; discountedPrice={product.get('discountedPrice')}; "
            f"presence={presence.get('presence')}; company_id={product.get('company_id')}"
        ),
    )
    counters = product.get("productOpinionCounters") or {}
    return ExtractedRecord(
        url=url,
        domain="prom.ua",
        extractor="adapter:prom:json",
        title=title,
        brand=_clean((product.get("manufacturerInfo") or {}).get("name")) or None,
        model_strings=[mpn] if mpn and not mpn.isdigit() else [],
        gtins=[gtin] if GTIN_RE.match(gtin) else [],
        breadcrumbs=breadcrumbs,
        specs=specs,
        offers=[offer],
        reviews=parse_opinions(opinions),
        rating_value=float(counters["rating"]) if counters.get("rating") else None,
        rating_count=int(counters["count"]) if counters.get("count") else None,
        description=_clean(product.get("descriptionPlain"))[:2000] or None,
        page_text=" ".join([title, *breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]),
    )


class PromAdapter(SiteAdapter):
    domain = "prom.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset(
        {Intent.SPECS, Intent.OFFERS, Intent.REVIEWS, Intent.ALL}
    )
    supports_keywords: ClassVar[bool] = True

    def is_product_url(self, url: str) -> bool:
        return PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def _rendered(self, page: FetchResult, fetch: FetchClient) -> FetchResult:
        if page.ok and ssr_skipped(page.body) and page.level < BROWSER_LEVEL:
            return await fetch.fetch(FetchRequest(url=page.url, min_level=BROWSER_LEVEL))
        return page

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        result = await self._rendered(await fetch.fetch(FetchRequest(url=search_url(model.core))), fetch)
        cache = readable(apollo_cache(result.body) if result.ok else None, result)
        hits: list[SearchHit] = []
        for rank, product in enumerate(listing_products(cache or {}), start=1):
            title = _clean(product.get("name"))
            if not product.get("id") or not self.mentions(model, title) or is_accessory(model, title):
                continue
            company = product.get("company") or {}
            hits.append(
                self.hit(
                    url=product_url(product["id"], product.get("urlText") or ""),
                    title=title,
                    rank=rank,
                    snippet=_clean(company.get("name")),
                    price=real_price(product.get("discountedPrice") or product.get("price")),
                )
            )
        return hits[:SEARCH_LIMIT]

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        result = await self._rendered(await fetch.fetch(FetchRequest(url=search_url(text))), fetch)
        cache = readable(apollo_cache(result.body) if result.ok else None, result)
        listings: list[Listing] = []
        for product in listing_products(cache or {}):
            title = _clean(product.get("name"))
            if not product.get("id") or not title:
                continue
            url = product_url(product["id"], product.get("urlText") or "")
            listings.append(listing(product, title, url, self.domain))
        return listings[:limit]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        page = await self._rendered(page, fetch)
        cache = apollo_cache(page.body) if page.ok else None
        product, opinions = card_data(cache) if cache else (None, [])
        if product is None:
            return await super().extract(url, page, fetch)
        return parse_card(url, product, opinions)


ADAPTER = PromAdapter()
