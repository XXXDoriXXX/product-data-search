import re
from typing import ClassVar
from urllib.parse import urlsplit

from lxml.html import HtmlElement

from picklens.domain import ExtractedRecord, FetchResult, Intent, SpecItem
from picklens.fetch.base import FetchClient
from picklens.identity.gtin import is_valid_gtin
from picklens.sites.base import SiteAdapter, html_record, with_specs

EAN_LABEL = "EAN код"
PRODUCT_PATH_RE = re.compile(r"^/products/(?:[a-z0-9-]+/)+[A-Za-z0-9-]+/p/\d{6,18}$")
SKIPPED_CRUMBS = frozenset({"Головна сторінка", "Продукти"})


def _text(node: HtmlElement) -> str:
    return " ".join(node.text_content().split())


def _value(node: HtmlElement) -> str:
    parts = [" ".join(part.split()) for part in node.itertext()]
    return ", ".join(part for part in parts if part)


def parse_tech_specs(tree: HtmlElement) -> list[SpecItem]:
    specs: list[SpecItem] = []
    seen: set[tuple[str | None, str, str]] = set()
    for block in tree.cssselect(".tech-specs"):
        heading = block.getprevious()
        group = (
            _text(heading)
            if heading is not None and "tech-specs-title" in (heading.get("class") or "")
            else None
        )
        for item in block.cssselect(".tech-specs__item"):
            labels = item.cssselect(".tech-specs__item-label")
            values = item.cssselect(".tech-specs__item-content")
            if not labels or not values:
                continue
            label, value = _text(labels[0]), _value(values[0])
            if not label or not value or (group, label, value) in seen:
                continue
            seen.add((group, label, value))
            specs.append(
                SpecItem(label=label, value=value, group=group or None, snippet=f"{label}: {value}"[:300])
            )
    return specs


def parse_product(url: str, body: str) -> ExtractedRecord | None:
    record, tree = html_record(url, body)
    if tree is None:
        return None
    specs = parse_tech_specs(tree)
    if not specs:
        return None
    merged = with_specs(record, url, specs, "adapter:gorenje:css")
    merged.specs = specs
    merged.brand = merged.brand or "Gorenje"
    merged.breadcrumbs = [
        c for c in merged.breadcrumbs if c not in SKIPPED_CRUMBS and c not in merged.model_strings
    ]
    eans = [re.sub(r"\D", "", s.value) for s in specs if s.label == EAN_LABEL]
    merged.gtins = [g for g in dict.fromkeys([*eans, *merged.gtins]) if is_valid_gtin(g)]
    merged.page_text = " ".join(
        [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
    ).strip()
    return merged


class GorenjeAdapter(SiteAdapter):
    domain = "ua.gorenje.com"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.REVIEWS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        return self.matches(url) and PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, page.body) if page.ok else None
        return record if record is not None else await super().extract(url, page, fetch)


ADAPTER = GorenjeAdapter()
