import json
import re
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

from lxml.html import HtmlElement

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
from pds.extract.structured import parse_html
from pds.extract.values import image_address, parse_date, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, load_json

BASE_URL = "https://eldorado.ua"
IMAGE_HOST = "https://i.eldorado.ua/"
API_BASE = "https://api.eldorado.ua/v1"
SEARCH_LIMIT = 10
KEYWORD_LIMIT = 20
REVIEWS_LIMIT = 10
USED_MARKERS = ("уцінка", "уценка", "мікропошкодж", "вживан", "б/в")
STATE_MARKER = '<template id="reduxStore"><script>'
PRODUCT_PATH_RE = re.compile(r"^/(?:uk/)?[a-z0-9_-]+/p\d+/?$")
GTIN_RE = re.compile(r"^\d{8}$|^\d{12,14}$")
SELL_STATUS = {
    "0": Availability.ON_ORDER,
    "1": Availability.OUT_OF_STOCK,
    "2": Availability.IN_STOCK,
    "3": Availability.IN_STOCK,
    "4": Availability.IN_STOCK,
    "5": Availability.PREORDER,
}
JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}


def search_url(query: str, limit: int = SEARCH_LIMIT) -> str:
    return (
        f"{API_BASE}/new_search?q={quote(query, safe='')}&limit={limit}"
        "&sort=relevance.asc&offset=0&showSimilarQueries"
    )


def comments_url(goods_id: str) -> str:
    return (
        f"{API_BASE}/comments?goods_id={goods_id}&type=%27r%27&limit={REVIEWS_LIMIT}"
        "&offset=0&returnCommentsList&lang=ua"
    )


def product_url(name: str, offer_id: str) -> str:
    return f"{BASE_URL}/uk/{name}/p{offer_id}/"


def parse_listing(item: dict[str, Any]) -> Listing | None:
    title = " ".join(str(item.get("title_ua") or item.get("title") or "").split())
    if not title or not item.get("name") or not item.get("offer_id"):
        return None
    price = parse_price(item.get("price"))
    old = parse_price(item.get("price_discount"))
    rated = bool(item.get("total_mark") and item.get("comments_number"))
    lowered = title.lower()
    return Listing(
        title=title,
        url=product_url(str(item["name"]), str(item["offer_id"])),
        domain="eldorado.ua",
        shop="Eldorado",
        price=price,
        old_price=old if old and price and old > price else None,
        rating=float(item["total_mark"]) if rated else None,
        rating_count=int(item["comments_number"]) if rated else None,
        availability=SELL_STATUS.get(str(item.get("sell_status") or ""), Availability.UNKNOWN),
        condition="used" if any(marker in lowered for marker in USED_MARKERS) else "new",
        details=" ".join(str(item.get("desc_small_ua") or item.get("desc_small") or "").split()),
        image_url=image_address([i.get("href") for i in item.get("images") or []], IMAGE_HOST),
    )


def redux_state(body: str) -> dict[str, Any] | None:
    start = body.find(STATE_MARKER)
    if start < 0:
        return None
    try:
        state, _ = json.JSONDecoder().raw_decode(body, start + len(STATE_MARKER))
    except json.JSONDecodeError:
        return None
    return state if isinstance(state, dict) else None


def _attribute_values(attribute: dict[str, Any]) -> list[str]:
    defaults = {str(d.get("id")): d for d in attribute.get("default_values") or []}
    values: list[str] = []
    for item in attribute.get("value") or []:
        default = defaults.get(str(item.get("value_default_id")))
        if default is not None:
            text = default.get("title_ua") or default.get("title")
        else:
            text = next(
                (
                    item[key]
                    for key in ("value_text_ua", "value_text", "value_int", "value_numeric")
                    if item.get(key) not in (None, "")
                ),
                None,
            )
            if text is None and item.get("value_checkbox") is not None:
                text = "так" if str(item["value_checkbox"]) == "1" else "ні"
        cleaned = " ".join(str(text or "").split())
        if cleaned:
            values.append(cleaned)
    return values


def parse_attributes(groups: list[dict[str, Any]]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    for group in groups:
        for attribute in group.get("attributes") or []:
            label = " ".join(str(attribute.get("title_ua") or attribute.get("title") or "").split())
            values = _attribute_values(attribute)
            if not label or not values:
                continue
            unit = " ".join(str(attribute.get("unit_ua") or attribute.get("unit") or "").split())
            value = ", ".join(f"{v} {unit}" if unit else v for v in values)
            specs.append(
                SpecItem(
                    label=label,
                    value=value,
                    group=group.get("name_ua") or group.get("name") or None,
                    snippet=f"{label}: {value}"[:300],
                )
            )
    return specs


def parse_comments(items: list[dict[str, Any]]) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for item in items:
        if str(item.get("parent_id") or "0") != "0" or item.get("type", "r") != "r":
            continue
        parts = [str(item.get("comment") or "").strip()]
        if item.get("advantages"):
            parts.append(f"Переваги: {str(item['advantages']).strip()}")
        if item.get("disadvantages"):
            parts.append(f"Недоліки: {str(item['disadvantages']).strip()}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        mark = (item.get("rating") or {}).get("rating_value")
        reviews.append(
            ReviewData(
                text=text,
                rating=float(mark) if mark else None,
                best_rating=5.0,
                published_at=parse_date(item.get("created_at")),
            )
        )
    return reviews


def html_breadcrumbs(tree: HtmlElement | None) -> list[str]:
    if tree is None:
        return []
    names = [" ".join(n.text_content().split()) for n in tree.cssselect('.product-crumbs [itemprop="name"]')]
    return [n for n in names if n]


def parse_state(url: str, state: dict[str, Any], body: str) -> ExtractedRecord | None:
    product = (state.get("reduxAsyncConnect") or {}).get("product")
    if not isinstance(product, dict) or not (product.get("title_ua") or product.get("title")):
        return None
    title = str(product.get("title_ua") or product.get("title"))
    brand = (product.get("manufacturer") or {}).get("title")
    breadcrumbs = html_breadcrumbs(parse_html(body)) or [
        str(b.get("title")) for b in (state.get("breadcrumbs") or {}).get("data") or [] if b.get("title")
    ]
    specs = parse_attributes((state.get("productAttributes") or {}).get("data") or [])
    status = str(product.get("sell_status") or "")
    price = parse_price(product.get("price"))
    offers = []
    if price is not None or status in SELL_STATUS:
        offers.append(
            OfferData(
                price=price,
                currency="UAH",
                availability=SELL_STATUS.get(status, Availability.UNKNOWN),
                shop="Eldorado",
                condition="new",
                url=url,
                snippet=(
                    f"price={product.get('price')}; price_discount={product.get('price_discount')}; "
                    f"sell_status={status}"
                ),
            )
        )
    barcode = str(product.get("sale_barcode") or "")
    mark = product.get("total_mark")
    return ExtractedRecord(
        url=url,
        domain="eldorado.ua",
        extractor="adapter:eldorado:json",
        title=title,
        brand=str(brand) if brand else None,
        gtins=[barcode] if GTIN_RE.match(barcode) else [],
        breadcrumbs=breadcrumbs,
        specs=specs,
        offers=offers,
        reviews=parse_comments((state.get("comments") or {}).get("commentsList") or []),
        rating_value=float(mark) if mark not in (None, "", "0", 0) else None,
        rating_count=int(product["comments_number"]) if product.get("comments_number") else None,
        page_text=" ".join([title, *breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]),
    )


class EldoradoAdapter(SiteAdapter):
    domain = "eldorado.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset(
        {Intent.SPECS, Intent.OFFERS, Intent.REVIEWS, Intent.ALL}
    )
    supports_keywords: ClassVar[bool] = True

    def is_product_url(self, url: str) -> bool:
        return PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        result = await fetch.fetch(
            FetchRequest(url=search_url(model.core), headers=JSON_HEADERS, max_level=1)
        )
        payload = load_json(result.body) if result.ok else None
        data = payload.get("data") if isinstance(payload, dict) else None
        items = data.get("collection") if isinstance(data, dict) else None
        hits: list[SearchHit] = []
        for rank, item in enumerate(items or [], start=1):
            title = str(item.get("title_ua") or item.get("title") or "")
            if not item.get("name") or not item.get("offer_id") or not self.mentions(model, title):
                continue
            hits.append(
                self.hit(
                    url=product_url(str(item["name"]), str(item["offer_id"])),
                    title=title,
                    rank=rank,
                    price=parse_price(item.get("price")),
                )
            )
        return hits[:SEARCH_LIMIT]

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        result = await fetch.fetch(
            FetchRequest(url=search_url(text, KEYWORD_LIMIT), headers=JSON_HEADERS, max_level=1)
        )
        payload = load_json(result.body) if result.ok else None
        data = payload.get("data") if isinstance(payload, dict) else None
        items = data.get("collection") if isinstance(data, dict) else None
        listings = [
            listing
            for item in items or []
            if isinstance(item, dict) and (listing := parse_listing(item)) is not None
        ]
        return listings[:limit]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        state = redux_state(page.body) if page.ok else None
        record = parse_state(url, state, page.body) if state else None
        if record is None:
            return await super().extract(url, page, fetch)
        product = (state or {}).get("reduxAsyncConnect", {}).get("product") or {}
        if product.get("id") and product.get("comments_number"):
            result = await fetch.fetch(
                FetchRequest(url=comments_url(str(product["id"])), headers=JSON_HEADERS, max_level=1)
            )
            payload = load_json(result.body) if result.ok else None
            items = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(items, list):
                record.reviews = parse_comments(items) or record.reviews
        return record


ADAPTER = EldoradoAdapter()
