import html
import re
from typing import ClassVar
from urllib.parse import quote, urlsplit

from lxml.html import HtmlElement

from pds.domain import (
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    ReviewData,
    SearchHit,
)
from pds.extract.values import parse_date
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, css_specs, html_record, load_json, with_specs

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
