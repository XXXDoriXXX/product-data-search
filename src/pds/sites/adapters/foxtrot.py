import html
import re
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import quote, urljoin, urlsplit

from lxml.html import HtmlElement

from pds.domain import (
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    Listing,
    ReviewData,
    SearchHit,
)
from pds.extract.structured import parse_html
from pds.extract.values import availability_from, image_address, parse_date, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, css_specs, html_record, load_json, with_specs

BASE_URL = "https://www.foxtrot.com.ua"
KEYWORD_PAGE = f"{BASE_URL}/uk/search"
SHOP = "Foxtrot"
USED_MARKERS = ("уцінка", "уценка", "мікропошкодж", "вживан", "б/в")
SEARCH_API = "https://foxtrot-api.evinent.site/api/search/autocomplete"
CITY_ID = 11
LANG_ID = 1
MAX_HITS = 10
PRODUCT_PATH_RE = re.compile(r"^/(?:uk|ru)/shop/[a-z0-9_-]*\d[a-z0-9_-]*\.html$")
GTIN_RE = re.compile(r"^\d{8}$|^\d{12,14}$")
RATING_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*/\s*(\d+)")
JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}


def search_url(query: str) -> str:
    return f"{SEARCH_API}/{CITY_ID}/{LANG_ID}/{quote(query, safe='')}/true"


def _text(node: HtmlElement | None) -> str:
    return " ".join(node.text_content().split()) if node is not None else ""


def _first(node: HtmlElement, selector: str) -> HtmlElement | None:
    found = node.cssselect(selector)
    return found[0] if found else None


def keyword_url(query: str) -> str:
    return f"{KEYWORD_PAGE}?query={quote(query, safe='')}"


def _condition(title: str) -> str:
    lowered = title.lower()
    return "used" if any(marker in lowered for marker in USED_MARKERS) else "new"


def _old_price(value: object, current: Decimal | None) -> Decimal | None:
    old = parse_price(value)
    return old if old is not None and current is not None and old > current else None


def _count(text: str) -> int | None:
    digits = re.search(r"\d+", text)
    return int(digits.group()) if digits else None


def parse_card(card: HtmlElement) -> Listing | None:
    link = _first(card, "a[data-ecom]")
    title = " ".join((card.get("data-title") or "").split()) or _text(_first(card, ".product-card__title"))
    if link is None or not link.get("href") or not title:
        return None
    rating = parse_price(_text(_first(card, ".product-rate span")))
    price = parse_price(card.get("data-price")) or parse_price(_text(_first(card, ".price--current")))
    return Listing(
        title=title,
        url=urljoin(BASE_URL, str(link.get("href"))),
        domain="foxtrot.com.ua",
        shop=SHOP,
        price=price,
        old_price=_old_price(_text(_first(card, ".price--old")), price),
        rating=float(rating) if rating else None,
        rating_count=_count(_text(_first(card, ".product-reviews-text"))) if rating else None,
        availability=availability_from(card.get("data-variant")),
        condition=_condition(title),
        details="безкоштовна доставка" if card.cssselect(".free-delivery") else "",
        image_url=image_address(card.xpath(".//img[contains(@src, 'PhotoNew')]/@src")),
    )


def parse_suggestion(item: dict[str, Any]) -> Listing | None:
    title = " ".join(str(item.get("title") or "").split())
    if not title or not item.get("url"):
        return None
    price = parse_price(item.get("price"))
    return Listing(
        title=title,
        url=urljoin(BASE_URL, str(item["url"])),
        domain="foxtrot.com.ua",
        shop=SHOP,
        price=price,
        old_price=_old_price(item.get("priceOld"), price),
        availability=availability_from(item.get("isAvailable")),
        condition=_condition(title),
        image_url=image_address(item.get("photoUrl")),
    )


def _normalized(text: str) -> str:
    return " ".join(html.unescape(text).split())


def parse_reviews(tree: HtmlElement, fallback: list[ReviewData]) -> list[ReviewData]:
    ratings = {_normalized(r.text): r.rating for r in fallback}
    reviews: list[ReviewData] = []
    for item in tree.cssselect(".pdp-main-reviews-tabs-content.active div.pdp-comment-item"):
        body = _text(_first(item, ".pdp-comment-item-text"))
        parts = [body]
        for info in item.cssselect(".pdp-comment-item-info"):
            label = _text(_first(info, "span")).rstrip(":")
            value = _text(_first(info, "p"))
            if label and value:
                parts.append(f"{label}: {value}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        rating_match = RATING_RE.search(_text(_first(item, ".pdp-comment-item-rating-num")))
        rating = float(rating_match.group(1).replace(",", ".")) if rating_match else ratings.get(body)
        reviews.append(
            ReviewData(
                text=text,
                rating=rating,
                best_rating=5.0,
                published_at=parse_date(_text(_first(item, ".pdp-comment-item-date"))),
            )
        )
    return reviews


def _fallback_reviews(reviews: list[ReviewData]) -> list[ReviewData]:
    return [r.model_copy(update={"text": _normalized(r.text)}) for r in reviews]


class FoxtrotAdapter(SiteAdapter):
    domain = "foxtrot.com.ua"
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
        products = payload.get("products") if isinstance(payload, dict) else None
        hits: list[SearchHit] = []
        for rank, item in enumerate(products or [], start=1):
            title = str(item.get("title") or "")
            url = item.get("url")
            if not url or not self.mentions(model, title):
                continue
            hits.append(self.hit(url=str(url), title=title, rank=rank, price=item.get("price")))
        return hits[:MAX_HITS]

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        page = await fetch.fetch(FetchRequest(url=keyword_url(text), max_level=1))
        tree = parse_html(page.body) if page.ok else None
        cards = tree.cssselect(".product-grid div.product-card") if tree is not None else []
        listings = [listing for card in cards if (listing := parse_card(card)) is not None]
        if not listings:
            result = await fetch.fetch(FetchRequest(url=search_url(text), headers=JSON_HEADERS, max_level=1))
            payload = load_json(result.body) if result.ok else None
            products = payload.get("products") if isinstance(payload, dict) else None
            listings = [
                listing
                for item in products or []
                if isinstance(item, dict) and (listing := parse_suggestion(item)) is not None
            ]
        return listings[:limit]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record, tree = html_record(url, page.body) if page.ok else (None, None)
        if tree is None:
            return await super().extract(url, page, fetch)
        specs = css_specs(
            tree,
            ".pdp-main-properties-row",
            ".pdp-main-properties-name",
            "div.pdp-main-properties",
            ".pdp-main-properties-title",
        )
        if not specs:
            return await super().extract(url, page, fetch)
        merged = with_specs(record, url, specs, "adapter:foxtrot:css")
        codes = [*merged.model_strings, *merged.gtins]
        merged.gtins = list(dict.fromkeys(c for c in codes if GTIN_RE.match(c)))
        merged.model_strings = []
        merged.title = merged.title or _text(_first(tree, "h1")) or None
        merged.reviews = parse_reviews(tree, _fallback_reviews(merged.reviews)) or _fallback_reviews(
            merged.reviews
        )
        for offer in merged.offers:
            offer.shop = offer.shop or "Foxtrot"
        merged.page_text = " ".join(
            [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
        )
        return merged


ADAPTER = FoxtrotAdapter()
