import re
from typing import Any, ClassVar
from urllib.parse import urlencode, urlsplit

from lxml.html import HtmlElement

from picklens.domain import (
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    ReviewData,
    SearchHit,
)
from picklens.extract.structured import parse_html
from picklens.extract.values import parse_date
from picklens.fetch.base import FetchClient
from picklens.identity.normalizer import ModelId
from picklens.sites.base import SiteAdapter, css_specs, html_record, load_json, with_specs

HOST = "https://www.lg.com"
REVIEWS_API = "https://www.lg.com/ua/mkt/ajax/reviews/getReviewsCommentsAll"
CATEGORIES = (
    "refrigerators",
    "freezers",
    "washing-machines",
    "dryer-machines",
    "microwave-ovens",
    "vacuum-cleaners",
    "built-in-appliances",
    "air-purifiers",
    "dishwashers",
)
PRODUCT_PATH_RE = re.compile(
    rf"^/ua/(?:{'|'.join(CATEGORIES)})/lg-[A-Za-z0-9][A-Za-z0-9.-]*\d[A-Za-z0-9.-]*$"
)
PREFIX_CATEGORIES = (
    ("DC", "dryer-machines"),
    ("DK", "dryer-machines"),
    ("RH", "dryer-machines"),
    ("RC", "dryer-machines"),
    ("A9", "vacuum-cleaners"),
    ("G", "refrigerators"),
    ("F", "washing-machines"),
    ("M", "microwave-ovens"),
    ("V", "vacuum-cleaners"),
)
HYPHENATED_PREFIX_RE = re.compile(r"^G[A-Z]")
FORM_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
}


def _text(node: HtmlElement | None) -> str:
    return " ".join(node.text_content().split()) if node is not None else ""


def category_for(model: ModelId) -> str | None:
    for prefix, category in PREFIX_CATEGORIES:
        if model.core.startswith(prefix):
            return category
    return None


def url_slug(model: ModelId) -> str:
    core = model.core
    return f"{core[:2]}-{core[2:]}" if HYPHENATED_PREFIX_RE.match(core) else core


def candidate_urls(model: ModelId) -> list[str]:
    category = category_for(model)
    if category is None:
        return []
    slug = url_slug(model)
    return [f"{HOST}/ua/{category}/lg-{slug}", f"{HOST}/ua/{category}/lg-{slug.lower()}"]


def reviews_request(model_id: str) -> FetchRequest:
    body = urlencode(
        {"modelId": model_id, "page": 1, "pagePosition": "", "mostHelpful": "", "sortBy": "sort2"}
    )
    return FetchRequest(url=REVIEWS_API, method="POST", body=body, headers=FORM_HEADERS, max_level=1)


def _input_value(tree: HtmlElement, element_id: str) -> str | None:
    found = tree.xpath(f'//input[@id="{element_id}"]/@value')
    value = str(found[0]).strip() if found else ""
    return value or None


def model_code(tree: HtmlElement) -> str | None:
    found = tree.xpath('//*[contains(@itemtype, "schema.org/Product")]//meta[@itemprop="sku"]/@content')
    value = str(found[0]).strip() if found else ""
    return value or _input_value(tree, "modelName")


def parse_reviews(payload: Any) -> tuple[list[ReviewData], int | None]:
    data = payload.get("data") if isinstance(payload, dict) else None
    blocks = data if isinstance(data, list) else []
    items = [
        r for b in blocks if isinstance(b, dict) for r in b.get("reviewList") or [] if isinstance(r, dict)
    ]
    reviews: list[ReviewData] = []
    total: int | None = None
    for item in items:
        if str(item.get("useFlag") or "Y") != "Y":
            continue
        total = int(item["total"]) if str(item.get("total") or "").isdigit() else total
        text = "\n".join(
            p
            for p in (" ".join(str(item.get("title") or "").split()), str(item.get("review") or "").strip())
            if p
        )
        if not text:
            continue
        rating = item.get("rating")
        reviews.append(
            ReviewData(
                text=text,
                rating=float(rating) if isinstance(rating, int | float) else None,
                best_rating=5.0,
                published_at=parse_date(item.get("creationDate")),
            )
        )
    return reviews, total


def parse_product(url: str, body: str) -> tuple[ExtractedRecord, str | None] | None:
    record, tree = html_record(url, body)
    if tree is None:
        return None
    specs = css_specs(tree, ".tech-spacs-contents dl", "dt", "dd", ".tech-spacs-title")
    if not specs:
        return None
    merged = with_specs(record, url, specs, "adapter:lg:css")
    merged.specs = specs
    merged.brand = "LG"
    model_name = model_code(tree)
    if model_name:
        merged.model_strings = [model_name]
    headline = " ".join(_text(h) for h in tree.cssselect("h1")[:1]).strip(" |")
    merged.title = " ".join(p for p in ("LG", model_name, headline) if p) if model_name else merged.title
    merged.breadcrumbs = [_text(li) for li in tree.cssselect(".breadcrumb li") if _text(li)]
    merged.offers = [o for o in merged.offers if o.price is not None]
    merged.page_text = " ".join(
        [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
    ).strip()
    return merged, _input_value(tree, "modelId")


class LgAdapter(SiteAdapter):
    domain = "lg.com"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.REVIEWS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        return self.matches(url) and PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        for url in candidate_urls(model):
            page = await fetch.fetch(FetchRequest(url=url, max_level=1))
            if not page.ok or not self.is_product_url(page.final_url or url):
                continue
            tree = parse_html(page.body)
            if tree is None:
                continue
            code = model_code(tree) or ""
            if not self.mentions(model, code):
                continue
            headline = " ".join(_text(h) for h in tree.cssselect("h1")[:1]).strip(" |")
            return [self.hit(url=page.final_url or url, title=f"LG {code} {headline}".strip(), rank=1)]
        return []

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        if self.is_product_url(url) and page.final_url and not self.is_product_url(page.final_url):
            return None
        parsed = parse_product(url, page.body) if page.ok else None
        if parsed is None:
            return await super().extract(url, page, fetch)
        record, model_id = parsed
        if model_id:
            result = await fetch.fetch(reviews_request(model_id))
            reviews, total = parse_reviews(load_json(result.body)) if result.ok else ([], None)
            record.reviews = reviews
            record.rating_count = total or record.rating_count
        return record


ADAPTER = LgAdapter()
