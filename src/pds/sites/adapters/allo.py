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

HOST = "https://allo.ua"
SEARCH_URL = "https://allo.ua/ua/catalogsearch/result/"
STATE_NAME = "__ALLO__"
PRODUCT_PATH_RE = re.compile(r"^/(?:(?:ua|ru)/)?(?!(?:ua|ru)/)([a-z0-9_-]+)/([a-z0-9_-]+\.html)$")
MAX_SEARCH_HITS = 10
ALLO_SHOP = "ALLO"
STOCK_STATUS: dict[object, Availability] = {1: Availability.IN_STOCK, 0: Availability.OUT_OF_STOCK}


def product_path(url: str) -> tuple[str, str] | None:
    match = PRODUCT_PATH_RE.match(urlsplit(url).path)
    return (match.group(1), match.group(2)) if match else None


def canonical_url(url: str) -> str:
    path = product_path(url)
    return f"{HOST}/ua/{path[0]}/{path[1]}" if path else url


def photo_url(item: dict[str, Any]) -> str | None:
    photos = _dict(item.get("gallery")).get("gallery") or [None]
    return image_address(_dict(photos[0]).get("image_xl"))


def search_url(query: str) -> str:
    return f"{SEARCH_URL}?{urlencode({'q': query})}"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", str(value or "")).split())


def _float(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if number > 0 else None


def _state(body: str) -> dict[str, Any]:
    return _dict(_dict(nuxt_state(body, STATE_NAME)).get("state"))


def parse_specs(view: dict[str, Any]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    for group in _dict(view.get("specs")).get("specs_list") or []:
        if not isinstance(group, dict):
            continue
        title = _text(group.get("title")) or None
        for item in group.get("items") or []:
            if not isinstance(item, dict):
                continue
            label = _text(item.get("label"))
            values = [_text(v.get("value")) for v in item.get("values") or [] if isinstance(v, dict)]
            value = ", ".join(v for v in values if v)
            if not label or not value:
                continue
            specs.append(SpecItem(label=label, value=value, group=title, snippet=f"{label}: {value}"[:300]))
    return specs


def parse_reviews(view: dict[str, Any]) -> list[ReviewData]:
    comments = _dict(_dict(view.get("discussion")).get("comments"))
    reviews: list[ReviewData] = []
    for item in comments.get("items") or []:
        if not isinstance(item, dict) or item.get("type") != "review":
            continue
        parts = [_text(item.get("text"))]
        if item.get("advantages"):
            parts.append(f"Переваги: {_text(item['advantages'])}")
        if item.get("flaws"):
            parts.append(f"Недоліки: {_text(item['flaws'])}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        reviews.append(
            ReviewData(
                text=text,
                rating=_float(_dict(item.get("rating")).get("value")),
                best_rating=5.0,
                published_at=parse_date(_dict(item.get("date_label")).get("date_published")),
            )
        )
    return reviews


def parse_offer(url: str, view: dict[str, Any]) -> OfferData | None:
    product = _dict(view.get("product"))
    extra = _dict(product.get("additional"))
    price = parse_price(extra.get("special_price")) or parse_price(extra.get("price"))
    availability = STOCK_STATUS.get(extra.get("stock_status"), Availability.UNKNOWN)
    if price is None and availability != Availability.OUT_OF_STOCK:
        return None
    seller = _text(_dict(_dict(view.get("seller")).get("logotype")).get("label")) or ALLO_SHOP
    return OfferData(
        price=price,
        currency="UAH",
        availability=availability,
        shop=seller,
        condition="new",
        url=str(product.get("product_url") or url),
        snippet=(
            f"price={extra.get('price')}; special_price={extra.get('special_price')}; "
            f"stock_status={extra.get('stock_status')}; seller={seller}"
        )[:500],
    )


def parse_product(url: str, state: dict[str, Any]) -> ExtractedRecord | None:
    view = _dict(state.get("product-view"))
    product = _dict(view.get("product"))
    title = _text(product.get("name") or product.get("title"))
    if not product.get("id") or not title:
        return None
    crumbs = [
        _text(c.get("label"))
        for c in _dict(state.get("common")).get("breadcrumbs") or []
        if isinstance(c, dict) and c.get("label")
    ]
    specs = parse_specs(view)
    offer = parse_offer(url, view)
    short = _dict(_dict(view.get("review")).get("short_info"))
    count = short.get("reviews_count")
    return ExtractedRecord(
        url=url,
        domain="allo.ua",
        extractor="adapter:allo:json",
        title=title,
        brand=_text(product.get("brand")) or None,
        breadcrumbs=crumbs,
        specs=specs,
        offers=[offer] if offer else [],
        reviews=parse_reviews(view),
        rating_value=_float(short.get("rating_count")),
        rating_count=int(count) if isinstance(count, int) and count > 0 else None,
        description=_text(product.get("description"))[:2000] or None,
        page_text=" ".join([title, *crumbs, *(f"{s.label}: {s.value}" for s in specs)]),
    )


class AlloAdapter(SiteAdapter):
    domain = "allo.ua"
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
        state = readable(_state(page.body) if page.ok else None, page) or {}
        listing = _dict(state.get("catalog/category/product-list"))
        hits: list[SearchHit] = []
        for rank, item in enumerate(listing.get("products") or [], start=1):
            if not isinstance(item, dict) or not item.get("url"):
                continue
            title = _text(item.get("name"))
            if not self.mentions(model, title):
                continue
            attributes = [
                f"{_text(a.get('label'))}: {_text(a.get('value'))}"
                for a in item.get("description_attributes") or []
                if isinstance(a, dict)
            ]
            hits.append(
                self.hit(
                    url=canonical_url(str(item["url"])),
                    title=title,
                    rank=rank,
                    snippet="; ".join(attributes),
                    price=_dict(item.get("price")).get("price"),
                )
            )
            if len(hits) >= MAX_SEARCH_HITS:
                break
        return hits

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        page = await fetch.fetch(FetchRequest(url=search_url(text)))
        state = readable(_state(page.body) if page.ok else None, page) or {}
        listing = _dict(state.get("catalog/category/product-list"))
        listings: list[Listing] = []
        for item in listing.get("products") or []:
            if not isinstance(item, dict) or not item.get("url") or not item.get("name"):
                continue
            attributes = [
                f"{_text(a.get('label'))}: {_text(a.get('value'))}"
                for a in item.get("description_attributes") or []
                if isinstance(a, dict)
            ]
            listings.append(
                Listing(
                    title=_text(item.get("name")),
                    url=canonical_url(str(item["url"])),
                    domain=self.domain,
                    shop=ALLO_SHOP,
                    price=parse_price(_dict(item.get("price")).get("price")),
                    details="; ".join(attributes[:4]),
                    image_url=photo_url(item),
                )
            )
            if len(listings) >= limit:
                break
        return listings

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, _state(page.body)) if page.ok else None
        if record is None:
            return await super().extract(url, page, fetch)
        tree = parse_html(page.body)
        json_ld = record_from_json_ld(tree, url) if tree is not None else None
        return merge_records(record, json_ld) if json_ld is not None else record


ADAPTER = AlloAdapter()
