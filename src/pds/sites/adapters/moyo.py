import re
from datetime import UTC, datetime
from typing import ClassVar
from urllib.parse import urlencode, urlsplit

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
from pds.extract.values import availability_from, image_address, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, css_specs, html_record, with_specs

HOST = "https://www.moyo.ua"
SEARCH_URL = "https://www.moyo.ua/ua/search/new/"
SHOP = "MOYO"
BARCODE_LABEL = "Штрихкод"
PRODUCT_PATH_RE = re.compile(r"^/(?:ua/)?([a-z0-9_-]+)/(\d+)\.html$")
MAX_SEARCH_HITS = 10
MAX_DETAIL_SPECS = 3
CARD_SELECTOR = "div.product-card[data-product_id]"
MODEL_LABEL = "Модель"
USED_RE = re.compile(r"вжив|б/у|уцін|уцен", re.I)
MONTHS = {
    name: index
    for index, names in enumerate(
        [
            ("січня", "января"),
            ("лютого", "февраля"),
            ("березня", "марта"),
            ("квітня", "апреля"),
            ("травня", "мая"),
            ("червня", "июня"),
            ("липня", "июля"),
            ("серпня", "августа"),
            ("вересня", "сентября"),
            ("жовтня", "октября"),
            ("листопада", "ноября"),
            ("грудня", "декабря"),
        ],
        start=1,
    )
    for name in names
}
DATE_RE = re.compile(r"(\d{1,2})\s+([а-яіїєґ]+)\s+(\d{4})", re.I)


def product_path(url: str) -> tuple[str, str] | None:
    match = PRODUCT_PATH_RE.match(urlsplit(url).path)
    return (match.group(1), match.group(2)) if match else None


def canonical_url(url: str) -> str:
    path = product_path(url)
    return f"{HOST}/ua/{path[0]}/{path[1]}.html" if path else url


def search_url(query: str) -> str:
    return f"{SEARCH_URL}?{urlencode({'q': query})}"


def page_url(query: str, page: int) -> str:
    return f"{search_url(query)}&page={page}"


def _text(node: HtmlElement | None) -> str:
    return " ".join(node.text_content().split()) if node is not None else ""


def _first(node: HtmlElement, selector: str) -> HtmlElement | None:
    found = node.cssselect(selector)
    return found[0] if found else None


def _meta(node: HtmlElement, selector: str) -> float | None:
    found = _first(node, selector)
    try:
        return float(str(found.get("content")).replace(",", ".")) if found is not None else None
    except ValueError:
        return None


def parse_review_date(text: str) -> datetime | None:
    match = DATE_RE.search(text)
    month = MONTHS.get(match.group(2).lower()) if match else None
    if match is None or month is None:
        return None
    return datetime(int(match.group(3)), month, int(match.group(1)), tzinfo=UTC)


def parse_reviews(tree: HtmlElement) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for block in tree.cssselect(".js-reviews-list .product_review-item_block.js-parent-comment"):
        parts = [_text(_first(block, ".product_review-item_text"))]
        for advantage in block.cssselect(".product_review-item_advantages"):
            title = "Недоліки" if "negative" in (advantage.get("class") or "") else "Переваги"
            value = _text(_first(advantage, ".product_review-item_advantages_text"))
            if value:
                parts.append(f"{title}: {value}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        reviews.append(
            ReviewData(
                text=text,
                rating=_meta(block, "[itemprop=reviewRating] meta[itemprop=ratingValue]"),
                best_rating=_meta(block, "[itemprop=reviewRating] meta[itemprop=bestRating]") or 5.0,
                published_at=parse_review_date(_text(_first(block, ".product_review-item_date"))),
            )
        )
    return reviews


def parse_product(url: str, body: str) -> ExtractedRecord | None:
    record, tree = html_record(url, body)
    if record is None or tree is None:
        return None
    specs = css_specs(
        tree,
        "tr.product_characteristics_list_item",
        "td.key",
        "td.value",
        "h3.product_characteristics_subtitle",
    )
    if not specs:
        return None
    merged = with_specs(record, url, specs, "adapter:moyo:css")
    merged.specs = specs
    merged.breadcrumbs = [
        _text(n)
        for n in tree.cssselect("ol.breadcrumbs [itemprop=itemListElement] [itemprop=name]")
        if _text(n)
    ]
    barcodes = [re.sub(r"\D", "", s.value) for s in specs if s.label == BARCODE_LABEL]
    merged.gtins = list(dict.fromkeys([*merged.gtins, *(b for b in barcodes if len(b) in (8, 12, 13, 14))]))
    merged.reviews = parse_reviews(tree)
    rating = _first(tree, "[itemprop=aggregateRating]")
    if rating is not None:
        merged.rating_value = _meta(rating, "meta[itemprop=ratingValue]") or merged.rating_value
        count = _meta(rating, "meta[itemprop=reviewCount]")
        merged.rating_count = int(count) if count else merged.rating_count
    for offer in merged.offers:
        offer.shop = SHOP
    merged.page_text = " ".join(
        [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
    ).strip()
    return merged


def card_details(card: HtmlElement) -> str:
    facts: list[str] = []
    for item in card.cssselect("ul.product-card_info_list li"):
        label = _text(_first(item, ".key")).rstrip(":").strip()
        value = _text(_first(item, ".value"))
        if label and value and label != MODEL_LABEL and len(facts) < MAX_DETAIL_SPECS:
            facts.append(f"{label}: {value}")
    reviews = _text(_first(card, ".reviews-count"))
    if reviews.isdigit() and int(reviews) > 0:
        facts.append(f"{reviews} відгуків")
    return "; ".join(facts)


def card_listing(card: HtmlElement) -> Listing | None:
    title = " ".join(str(card.get("data-name") or "").split())
    links = [str(a.get("href")) for a in card.cssselect("a[href]") if product_path(str(a.get("href")))]
    if not title or not links:
        return None
    return Listing(
        title=title,
        url=canonical_url(links[0]),
        domain="moyo.ua",
        shop=SHOP,
        price=parse_price(card.get("data-price")),
        availability=availability_from(card.get("data-status-product")),
        condition="used" if USED_RE.search(title) else "new",
        details=card_details(card),
        image_url=image_address(card.get("data-img")),
    )


def has_page(tree: HtmlElement, page: int) -> bool:
    return any(f"page={page}" in str(a.get("href")) for a in tree.cssselect("[class*=pagination] a[href]"))


class MoyoAdapter(SiteAdapter):
    domain = "moyo.ua"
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
        tree = parse_html(page.body) if page.ok else None
        hits: list[SearchHit] = []
        cards = tree.cssselect("div.product-card[data-product_id]") if tree is not None else []
        for rank, card in enumerate(cards, start=1):
            title = " ".join(str(card.get("data-name") or "").split())
            links = [str(a.get("href")) for a in card.cssselect("a[href]")]
            links = [link for link in links if self.is_product_url(link)]
            if not links or not self.mentions(model, title):
                continue
            status = str(card.get("data-status-product") or "")
            hits.append(
                self.hit(
                    url=canonical_url(links[0]),
                    title=title,
                    rank=rank,
                    snippet=f"{card.get('data-category') or ''}; {status}".strip("; "),
                    price=card.get("data-price"),
                )
            )
            if len(hits) >= MAX_SEARCH_HITS:
                break
        return hits

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        listings: dict[str, Listing] = {}
        for url in (search_url(text), page_url(text, 2)):
            page = await fetch.fetch(FetchRequest(url=url))
            tree = parse_html(page.body) if page.ok else None
            if tree is None:
                break
            for card in tree.cssselect(CARD_SELECTOR):
                listing = card_listing(card)
                if listing is not None:
                    listings.setdefault(listing.url, listing)
            if len(listings) >= limit or not has_page(tree, 2):
                break
        return list(listings.values())[:limit]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, page.body) if page.ok else None
        return record if record is not None else await super().extract(url, page, fetch)


ADAPTER = MoyoAdapter()
