import re
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

from lxml.html import HtmlElement

from picklens.domain import (
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    ReviewData,
    SearchHit,
)
from picklens.extract.structured import json_ld_nodes
from picklens.extract.values import parse_date
from picklens.fetch.base import FetchClient
from picklens.identity.normalizer import ModelId, compact
from picklens.sites.base import SiteAdapter, css_specs, html_record, load_json, with_specs

HOST = "https://www.samsung.com"
CARD_API = "https://searchapi.samsung.com/v6/front/b2c/product/card/detail/newhybris"
CARD_FLAGS = "saleSkuYN=N&onlyRequestSkuYN=N&keySummaryYN=N&keySpecYN=N&quicklookYN=N&commonCodeYN=N"
MARKET_TAILS = ("/UA", "UA", "U1", "LE", "")
SHOP = "Samsung Україна"
TITLE_SUFFIX_RE = re.compile(r"\s*\|\s*Samsung.*$")
CATEGORIES = (
    "refrigerators",
    "washers-and-dryers",
    "dishwashers",
    "cooking-appliances",
    "microwave-ovens",
    "vacuum-cleaners",
    "air-conditioners",
    "air-care",
)
PRODUCT_PATH_RE = re.compile(
    rf"^/ua/(?:{'|'.join(CATEGORIES)})/[a-z0-9-]+/"
    r"(?:[a-z0-9-]+-)?[a-z]{1,4}\d{2}[a-z0-9]{3,}(?:-[a-z0-9]{1,3})?/$"
)
SPEC_ROW = (
    ".pdd32-product-spec__item:not(.pdd32-product-spec__item--overview) li.pdd32-product-spec__content-item"
)
JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}
MAX_HITS = 10
ZERO_WIDTH_SPACE = chr(0x200B)


def model_codes(model: ModelId) -> list[str]:
    if model.suffix:
        return [model.full]
    return [f"{model.core}{tail}" for tail in MARKET_TAILS]


def is_same_model(model: ModelId, code: str) -> bool:
    if SiteAdapter.mentions(model, code):
        return True
    return compact(code) in {compact(c) for c in model_codes(model)}


def card_url(codes: list[str]) -> str:
    joined = ",".join(quote(code, safe="") for code in codes)
    return f"{CARD_API}?siteCode=ua&modelList={joined}&{CARD_FLAGS}"


def _clean(value: object) -> str:
    return " ".join(str(value or "").replace(ZERO_WIDTH_SPACE, " ").split())


def parse_cards(payload: Any) -> list[dict[str, Any]]:
    response = payload.get("response") if isinstance(payload, dict) else None
    data = response.get("resultData") if isinstance(response, dict) else None
    products = data.get("productList") if isinstance(data, dict) else None
    return [m for p in products or [] for m in p.get("modelList") or [] if isinstance(m, dict)]


def _sku(nodes: list[dict[str, Any]], tree: HtmlElement) -> str | None:
    for node in nodes:
        if node.get("sku"):
            return _clean(node["sku"])
    for element in tree.cssselect("[data-model-code]"):
        code = _clean(element.get("data-model-code"))
        if code and "{" not in code:
            return code
    return None


def _float(value: object) -> float | None:
    try:
        return float(str(value)) if value not in (None, "") else None
    except ValueError:
        return None


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def parse_reviews(nodes: list[dict[str, Any]]) -> tuple[list[ReviewData], float | None, int | None]:
    for node in nodes:
        items = node.get("review")
        if not isinstance(items, list):
            continue
        reviews: list[ReviewData] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            text = "\n".join(
                p for p in (_clean(item.get("headline")), str(item.get("reviewBody") or "").strip()) if p
            )
            if not text:
                continue
            rating = _dict(item.get("reviewRating"))
            reviews.append(
                ReviewData(
                    text=text,
                    rating=_float(rating.get("ratingValue")),
                    best_rating=_float(rating.get("bestRating")) or 5.0,
                    published_at=parse_date(item.get("datePublished")),
                )
            )
        aggregate = _dict(node.get("aggregateRating"))
        count = _float(aggregate.get("ratingCount") or aggregate.get("reviewCount"))
        return reviews, _float(aggregate.get("ratingValue")), int(count) if count else None
    return [], None, None


def parse_product(url: str, body: str) -> ExtractedRecord | None:
    record, tree = html_record(url, body)
    if tree is None:
        return None
    specs = css_specs(
        tree,
        SPEC_ROW,
        ".pdd32-product-spec__content-item-title",
        ".pdd32-product-spec__content-item-desc",
        ".pdd32-product-spec__title",
    )
    if not specs:
        return None
    nodes = json_ld_nodes(tree)
    merged = with_specs(record, url, specs, "adapter:samsung:css")
    merged.specs = specs
    merged.brand = merged.brand or "Samsung"
    sku = _sku(nodes, tree)
    if sku:
        merged.model_strings = [sku]
    head = _clean(tree.findtext(".//title"))
    head = TITLE_SUFFIX_RE.sub("", head)
    if sku and sku in head:
        merged.title = head
    merged.breadcrumbs = [_clean(b) for b in merged.breadcrumbs if _clean(b)]
    reviews, rating, count = parse_reviews(nodes)
    merged.reviews = reviews
    merged.rating_value = rating or merged.rating_value
    merged.rating_count = count or merged.rating_count
    for offer in merged.offers:
        offer.shop = SHOP
    merged.page_text = " ".join(
        [
            merged.title or "",
            *merged.model_strings,
            *merged.breadcrumbs,
            *(f"{s.label}: {s.value}" for s in specs),
        ]
    ).strip()
    return merged


class SamsungAdapter(SiteAdapter):
    domain = "samsung.com"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.OFFERS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        parts = urlsplit(url)
        return self.matches(url) and PRODUCT_PATH_RE.match(parts.path) is not None

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        result = await fetch.fetch(
            FetchRequest(url=card_url(model_codes(model)), headers=JSON_HEADERS, max_level=1)
        )
        cards = parse_cards(load_json(result.body)) if result.ok else []
        hits: list[SearchHit] = []
        seen: set[str] = set()
        for rank, card in enumerate(cards, start=1):
            code = _clean(card.get("modelCode"))
            path = str(card.get("pdpUrl") or card.get("originPdpUrl") or "")
            if not path or not is_same_model(model, code):
                continue
            url = path if path.startswith("http") else f"{HOST}{path}"
            if url in seen:
                continue
            seen.add(url)
            hits.append(
                self.hit(
                    url=url,
                    title=_clean(f"{card.get('displayName') or ''} {code}"),
                    rank=rank,
                    snippet=f"{code}; {card.get('stockStatusText') or ''}".strip("; "),
                    price=card.get("promotionPrice") or card.get("price"),
                )
            )
        return hits[:MAX_HITS]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        if self.is_product_url(url) and page.final_url and not self.is_product_url(page.final_url):
            return None
        record = parse_product(url, page.body) if page.ok else None
        return record if record is not None else await super().extract(url, page, fetch)


ADAPTER = SamsungAdapter()
