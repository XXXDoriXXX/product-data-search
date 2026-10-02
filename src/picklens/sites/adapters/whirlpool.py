import re
from typing import ClassVar
from urllib.parse import urljoin, urlsplit

from lxml.html import HtmlElement

from picklens.domain import ExtractedRecord, FetchRequest, FetchResult, Intent, SearchHit, SpecItem
from picklens.extract.structured import parse_html
from picklens.fetch.base import FetchClient
from picklens.identity.gtin import is_valid_gtin
from picklens.identity.normalizer import ModelId
from picklens.sites.base import SiteAdapter, html_record, with_specs

HOST = "https://www.whirlpool.com.ua"
BARCODE_LABEL = "Штрих-код"
HOME_CRUMBS = frozenset({"Головна", "Продукти"})
GROUP_SELECTOR = ".m-p-full-table__row, .m-product-specifications__tech"
GROUP_TITLE_SELECTOR = ".m-p-full-table__title, .m-product-specifications__tech--title"
LISTING_ITEM_SELECTOR = ".m-product-list-item[data-name], .m-listing-item[data-name]"
MAX_SEARCH_HITS = 10
PRODUCT_PATH_RE = re.compile(r"^/w/[a-z0-9-]+/\d{12}$")
CATEGORY_PATHS = (
    "/pobutova-tehnika/pral-ni-mashini/pral-ni-mashini",
    "/pobutova-tehnika/holodil-niki/holodil-niki",
    "/pobutova-tehnika/posudomijni-mashini/posudomijni-mashini",
    "/pobutova-tehnika/tehnika-dlya-kuhni/duhovi-shafi",
    "/pobutova-tehnika/tehnika-dlya-kuhni/varil-ni-poverhni",
    "/pobutova-tehnika/tehnika-dlya-kuhni/vityazhki",
    "/pobutova-tehnika/tehnika-dlya-kuhni/mikrohvil-ovi-pechi",
    "/pobutova-tehnika/pral-ni-mashini/sushil-ni-mashini",
    "/pobutova-tehnika/pral-ni-mashini/pral-no-sushil-ni-mashini",
    "/pobutova-tehnika/holodil-niki/morozil-niki",
    "/pobutova-tehnika/tehnika-dlya-kuhni/pliti",
)


def _text(node: HtmlElement) -> str:
    return " ".join(node.text_content().split())


def parse_spec_groups(tree: HtmlElement) -> list[SpecItem]:
    specs: list[SpecItem] = []
    seen: set[tuple[str, str]] = set()
    for row in tree.cssselect(GROUP_SELECTOR):
        heads = row.cssselect(GROUP_TITLE_SELECTOR)
        group = _text(heads[0]) if heads else ""
        flags: list[str] = []
        for item in row.cssselect("li"):
            text = _text(item)
            label, separator, value = text.partition(": ")
            label, value = label.strip(), value.strip()
            if not separator:
                if text:
                    flags.append(text)
                continue
            if not label or not value or (label, value) in seen:
                continue
            seen.add((label, value))
            specs.append(SpecItem(label=label, value=value, group=group or None, snippet=text[:300]))
        if group and flags and (group, ", ".join(flags)) not in seen:
            value = ", ".join(flags)
            seen.add((group, value))
            specs.append(SpecItem(label=group, value=value, group=group, snippet=f"{group}: {value}"[:300]))
    return specs


def parse_product(url: str, body: str, extractor: str, brand: str) -> ExtractedRecord | None:
    record, tree = html_record(url, body)
    if tree is None:
        return None
    specs = parse_spec_groups(tree)
    if not specs:
        return None
    merged = with_specs(record, url, specs, extractor)
    merged.specs = specs
    merged.brand = merged.brand or brand
    titles = [_text(h) for h in tree.cssselect("h1")]
    merged.title = merged.title or (titles[0] if titles else None)
    if not merged.model_strings and merged.title and " - " in merged.title:
        merged.model_strings = [merged.title.rsplit(" - ", 1)[1].strip()]
    merged.breadcrumbs = [c for c in merged.breadcrumbs if c not in HOME_CRUMBS and c != merged.title]
    barcodes = [re.sub(r"\D", "", s.value) for s in specs if s.label == BARCODE_LABEL]
    merged.gtins = [g for g in dict.fromkeys([*barcodes, *merged.gtins]) if is_valid_gtin(g)]
    merged.page_text = " ".join(
        [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
    ).strip()
    return merged


def listing_items(body: str, base_url: str) -> list[tuple[list[str], str, str]]:
    tree = parse_html(body)
    items: list[tuple[list[str], str, str]] = []
    for card in tree.cssselect(LISTING_ITEM_SELECTOR) if tree is not None else []:
        links = [urljoin(base_url, str(a.get("href"))) for a in card.cssselect("a[href]")]
        title = " ".join(str(card.get("data-name") or "").split())
        code = " ".join(str(card.get("data-commercial-code") or "").split())
        items.append((links, title, code))
    return items


class ListingSearchAdapter(SiteAdapter):
    host: ClassVar[str] = ""
    category_paths: ClassVar[tuple[str, ...]] = ()

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        for path in self.category_paths:
            page = await fetch.fetch(FetchRequest(url=self.host + path))
            if not page.ok:
                continue
            hits: list[SearchHit] = []
            for rank, (links, title, code) in enumerate(listing_items(page.body, self.host + path), start=1):
                urls = [link for link in links if self.is_product_url(link)]
                if not urls or not self.mentions(model, title, code):
                    continue
                hits.append(self.hit(url=urls[0], title=title, rank=rank, snippet=code))
            if hits:
                return hits[:MAX_SEARCH_HITS]
        return []


class WhirlpoolAdapter(ListingSearchAdapter):
    domain = "whirlpool.com.ua"
    host = HOST
    category_paths = CATEGORY_PATHS
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        return self.matches(url) and PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, page.body, "adapter:whirlpool:css", "Whirlpool") if page.ok else None
        return record if record is not None else await super().extract(url, page, fetch)


ADAPTER = WhirlpoolAdapter()
