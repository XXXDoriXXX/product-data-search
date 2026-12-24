import re
from typing import Any, ClassVar
from urllib.parse import urlencode, urlsplit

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
from pds.extract.structured import merge_records, parse_html, record_from_json_ld
from pds.extract.values import image_address, parse_date, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, readable
from pds.sites.js_state import nuxt_state

HOST = "https://hotline.ua"
SEARCH_URL = "https://hotline.ua/ua/sr/"
PRODUCT_PATH_RE = re.compile(r"^/(?:ua/)?([a-z0-9_]+-[a-z0-9_-]+)/([a-z0-9][a-z0-9_-]*)/?$")
MAX_SEARCH_HITS = 10
SKIPPED_VALUE_TYPES = frozenset({"vendor", "siteVendor"})
SHOP = "Hotline"
MAX_DETAIL_SPECS = 3
USED_RE = re.compile(r"вжив|б/у|уцін|уцен", re.I)


def product_path(url: str) -> tuple[str, str] | None:
    match = PRODUCT_PATH_RE.match(urlsplit(url).path)
    return (match.group(1), match.group(2)) if match else None


def canonical_url(url: str) -> str:
    path = product_path(url)
    return f"{HOST}/ua/{path[0]}/{path[1]}/" if path else url


def search_url(query: str) -> str:
    return f"{SEARCH_URL}?{urlencode({'q': query})}"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _nodes(connection: Any) -> list[dict[str, Any]]:
    edges = connection.get("edges") if isinstance(connection, dict) else connection
    return [_dict(e.get("node")) for e in edges or [] if isinstance(e, dict) and e.get("node")]


def _positive(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if number > 0 else None


def _text(value: Any) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", str(value or "")).split())


def parse_specs(product: dict[str, Any]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    group: str | None = None
    for node in _nodes(product.get("productValues")):
        title = _text(node.get("title"))
        if node.get("isHeader"):
            group = title.lstrip("#").strip() or None
            continue
        value = _text(node.get("value"))
        if not title or not value or node.get("type") in SKIPPED_VALUE_TYPES:
            continue
        specs.append(SpecItem(label=title, value=value, group=group, snippet=f"{title}: {value}"[:300]))
    return specs


def parse_offers(product: dict[str, Any], url: str) -> list[OfferData]:
    offers: list[OfferData] = []
    for node in _nodes(product.get("offers")):
        price = parse_price(node.get("price"))
        if price is None or node.get("visible") is False:
            continue
        delivery = _dict(node.get("delivery")).get("name")
        offers.append(
            OfferData(
                price=price,
                currency="UAH",
                availability=Availability.IN_STOCK,
                shop=_text(node.get("firmTitle")) or None,
                condition="new" if node.get("conditionId") in (0, None) else "used",
                url=url,
                snippet=(
                    f"firm={node.get('firmTitle')}; price={node.get('price')}; "
                    f"condition={node.get('condition')}; delivery={delivery}; shipping={node.get('shipping')}"
                )[:500],
            )
        )
    return offers


def parse_reviews(product: dict[str, Any]) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for node in _nodes(product.get("userReviews")):
        parts = [_text(node.get("reviewComment"))]
        if node.get("strengths"):
            parts.append(f"Переваги: {_text(node['strengths'])}")
        if node.get("weaknesses"):
            parts.append(f"Недоліки: {_text(node['weaknesses'])}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        rating = _positive(node.get("averageRating"))
        reviews.append(
            ReviewData(
                text=text,
                rating=rating / 10 if rating else None,
                best_rating=5.0,
                published_at=parse_date(node.get("createdAt")),
            )
        )
    return reviews


def parse_product(url: str, state: dict[str, Any]) -> ExtractedRecord | None:
    product = _dict(state.get("product"))
    if not product.get("_id") or not product.get("title"):
        return None
    brand = _text(_dict(product.get("vendor")).get("title")) or None
    title = " ".join(p for p in (brand, _text(product.get("title"))) if p)
    crumbs = [
        _text(c.get("title"))
        for c in _dict(state.get("breadcrumbs")).get("crumbs") or []
        if isinstance(c, dict) and c.get("title")
    ]
    specs = parse_specs(product)
    barcode = re.sub(r"\D", "", str(product.get("barcode") or ""))
    rating = _positive(product.get("rating"))
    short = [_text(s) for s in product.get("techShortSpecifications") or [] if _text(s)]
    kind = _text(product.get("type"))
    return ExtractedRecord(
        url=url,
        domain="hotline.ua",
        extractor="adapter:hotline:json",
        title=title,
        brand=brand,
        gtins=[barcode] if len(barcode) in (8, 12, 13, 14) else [],
        breadcrumbs=crumbs,
        specs=specs,
        offers=parse_offers(product, canonical_url(url)),
        reviews=parse_reviews(product),
        rating_value=rating / 10 if rating else None,
        description=_text(product.get("fullDescription")) or "; ".join(short) or None,
        page_text=" ".join([kind, title, *crumbs, *(f"{s.label}: {s.value}" for s in specs)]).strip(),
    )


def listing_details(item: dict[str, Any]) -> str:
    facts: list[str] = []
    low, high = parse_price(item.get("minPrice")), parse_price(item.get("maxPrice"))
    if high is not None and low is not None and high > low:
        facts.append(f"ціни від {low} до {high} грн")
    for spec in item.get("techShortSpecificationsList") or []:
        if isinstance(spec, dict) and spec.get("key") and spec.get("value"):
            facts.append(f"{_text(spec['key'])}: {_text(spec['value'])}")
        if len(facts) > MAX_DETAIL_SPECS:
            break
    return "; ".join(facts)


def search_listing(item: dict[str, Any]) -> Listing | None:
    brand = _text(_dict(item.get("vendor")).get("title"))
    name = " ".join(p for p in (brand, _text(item.get("title"))) if p)
    kind = _text(item.get("type"))
    if not item.get("url") or not name:
        return None
    title = name if not kind or kind.lower() in name.lower() else f"{kind} {name}"
    return Listing(
        title=title,
        url=canonical_url(f"{HOST}{item['url']}"),
        domain="hotline.ua",
        shop=SHOP,
        price=parse_price(item.get("minPrice")),
        price_kind=PriceKind.FROM if int(item.get("offerCount") or 0) > 1 else PriceKind.EXACT,
        offers_count=int(item["offerCount"]) if item.get("offerCount") else None,
        availability=Availability.IN_STOCK if item.get("offerCount") else Availability.UNKNOWN,
        condition="used" if USED_RE.search(title) else "new",
        details=listing_details(item),
        image_url=image_address(_dict(next(iter(item.get("imageLinks") or []), None)).get("big"), HOST),
    )


class HotlineAdapter(SiteAdapter):
    domain = "hotline.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset(
        {Intent.SPECS, Intent.OFFERS, Intent.REVIEWS, Intent.ALL}
    )
    supports_keywords: ClassVar[bool] = True

    def is_product_url(self, url: str) -> bool:
        return product_path(url) is not None

    def product_request(self, url: str) -> FetchRequest:
        return FetchRequest(url=canonical_url(url))

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        page = await fetch.fetch(FetchRequest(url=search_url(model.core)))
        state = readable(nuxt_state(page.body) if page.ok else None, page)
        found = _dict(_dict((state or {}).get("state")).get("sr")).get("productsSearch") or []
        hits: list[SearchHit] = []
        for rank, item in enumerate(found, start=1):
            if not isinstance(item, dict) or not item.get("url"):
                continue
            brand = _text(_dict(item.get("vendor")).get("title"))
            title = " ".join(p for p in (brand, _text(item.get("title"))) if p)
            if not self.mentions(model, title):
                continue
            short = "; ".join(_text(s) for s in item.get("techShortSpecifications") or [] if _text(s))
            hits.append(
                self.hit(
                    url=canonical_url(f"{HOST}{item['url']}"),
                    title=title,
                    rank=rank,
                    snippet=short,
                    price=item.get("minPrice"),
                )
            )
            if len(hits) >= MAX_SEARCH_HITS:
                break
        return hits

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        page = await fetch.fetch(FetchRequest(url=search_url(text)))
        state = readable(nuxt_state(page.body) if page.ok else None, page)
        found = _dict(_dict((state or {}).get("state")).get("sr")).get("productsSearch") or []
        listings: list[Listing] = []
        for item in found:
            listing = search_listing(item) if isinstance(item, dict) else None
            if listing is not None:
                listings.append(listing)
        return listings[:limit]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        state = nuxt_state(page.body) if page.ok else None
        record = parse_product(url, _dict((state or {}).get("state")))
        if record is None:
            return await super().extract(url, page, fetch)
        tree = parse_html(page.body)
        json_ld = record_from_json_ld(tree, url) if tree is not None else None
        return merge_records(record, json_ld) if json_ld is not None else record


ADAPTER = HotlineAdapter()
