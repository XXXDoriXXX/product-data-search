import json
import re
from typing import Any, ClassVar

from lxml.html import HtmlElement

from pds.domain import ExtractedRecord, FetchRequest, FetchResult, Intent, Listing, SearchHit, SpecItem
from pds.extract.generic import extract_structured
from pds.extract.structured import merge_records, parse_html
from pds.extract.values import parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId, find_model_in_text
from pds.registry import domain_of


class UnreadablePage(Exception):
    pass


def readable[T](state: T | None, page: FetchResult) -> T | None:
    if page.ok and not state:
        raise UnreadablePage(f"{page.url} answered without the data its search pages carry")
    return state


class SiteAdapter:
    domain: ClassVar[str] = ""
    searchable_for: ClassVar[frozenset[Intent]] = frozenset()
    supports_keywords: ClassVar[bool] = False

    def matches(self, url: str) -> bool:
        host = domain_of(url)
        return host == self.domain or host.endswith("." + self.domain)

    def is_product_url(self, url: str) -> bool:
        return True

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        return []

    def product_request(self, url: str) -> FetchRequest:
        return FetchRequest(url=url)

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        return []

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        return extract_structured(url, page.body)

    def hit(self, url: str, title: str, rank: int, snippet: str = "", price: object = None) -> SearchHit:
        return SearchHit(
            url=url,
            title=title,
            snippet=snippet,
            provider=f"site:{self.domain}",
            rank=rank,
            price=parse_price(price),
        )

    @staticmethod
    def mentions(model: ModelId, *texts: str | None) -> bool:
        return any(find_model_in_text(model, text or "") for text in texts)


def css_specs(
    tree: HtmlElement,
    row_selector: str,
    label_selector: str,
    value_selector: str,
    group_selector: str | None = None,
) -> list[SpecItem]:
    items: list[SpecItem] = []
    for row in tree.cssselect(row_selector):
        labels = row.cssselect(label_selector)
        values = row.cssselect(value_selector)
        if not labels or not values:
            continue
        label = " ".join(labels[0].text_content().split()).strip(" :")
        value = " ".join(" ".join(v.text_content().split()) for v in values).strip()
        if not label or not value or len(label) > 120:
            continue
        group = None
        if group_selector:
            ancestor = row.getparent()
            while ancestor is not None and group is None:
                heads = ancestor.cssselect(group_selector)
                if heads:
                    group = " ".join(heads[0].text_content().split())
                ancestor = ancestor.getparent()
        items.append(SpecItem(label=label, value=value, group=group, snippet=f"{label}: {value}"[:300]))
    return items


def html_record(url: str, body: str) -> tuple[ExtractedRecord | None, HtmlElement | None]:
    return extract_structured(url, body), parse_html(body)


def with_specs(
    record: ExtractedRecord | None, url: str, specs: list[SpecItem], extractor: str
) -> ExtractedRecord:
    base = ExtractedRecord(url=url, domain=domain_of(url), extractor=extractor, specs=specs)
    if record is None:
        return base
    merged = merge_records(base, record)
    merged.extractor = extractor if specs else record.extractor
    return merged


def load_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def embedded_json(body: str, pattern: str) -> Any:
    match = re.search(pattern, body, re.S)
    return load_json(match.group(1)) if match else None
