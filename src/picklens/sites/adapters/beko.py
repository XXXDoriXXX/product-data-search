import re
from typing import ClassVar
from urllib.parse import quote, urljoin, urlsplit

from lxml.html import HtmlElement

from picklens.domain import ExtractedRecord, FetchRequest, FetchResult, Intent, SearchHit, SpecItem
from picklens.extract.structured import parse_html
from picklens.fetch.base import FetchClient
from picklens.identity.gtin import is_valid_gtin
from picklens.identity.normalizer import ModelId
from picklens.sites.base import SiteAdapter, html_record, with_specs

HOST = "https://www.beko.com"
SEARCH_URL = (
    HOST + "/content/bekoglobal/ua/uk/ajax-container/jcr:content/root/responsivegrid/modalsearch.ajax.html"
)
PRODUCT_PATH_RE = re.compile(r"^/ua-uk/produkcia/[a-z0-9-]+/[a-z0-9-]*\d[a-z0-9-]*$")
SKIPPED_CRUMBS = frozenset({"Ukrainian", "Продукція"})
CHECKED = {"true": "Так", "false": "Ні"}
MAX_SEARCH_HITS = 10


def search_url(query: str) -> str:
    return f"{SEARCH_URL}?search={quote(query, safe='')}"


def _text(node: HtmlElement) -> str:
    return " ".join(node.text_content().split())


def _cell_value(cell: HtmlElement) -> str:
    return _text(cell) or CHECKED.get(str(cell.get("aria-checked") or ""), "")


def parse_properties(tree: HtmlElement) -> list[SpecItem]:
    items: dict[tuple[str, str], SpecItem] = {}
    for block in tree.cssselect(".ContentToggle__root"):
        rows = block.cssselect(".PropertyTable__row")
        if not rows:
            continue
        heads = block.cssselect(".ContentToggle__title")
        group = _text(heads[0]) if heads else None
        for row in rows:
            names = row.cssselect(".att_name")
            values = row.cssselect(".att_value")
            if not names or not values:
                continue
            label, value = _text(names[0]), _cell_value(values[0])
            if not label or not value:
                continue
            items[(label, value)] = SpecItem(
                label=label, value=value, group=group or None, snippet=f"{label}: {value}"[:300]
            )
    return list(items.values())


def _data_attribute(tree: HtmlElement, name: str) -> str:
    found = tree.cssselect(f"[{name}]")
    return " ".join(str(found[0].get(name) or "").split()) if found else ""


def parse_product(url: str, body: str) -> ExtractedRecord | None:
    record, tree = html_record(url, body)
    if tree is None:
        return None
    specs = parse_properties(tree)
    if not specs:
        return None
    merged = with_specs(record, url, specs, "adapter:beko:css")
    merged.specs = specs
    merged.brand = "Beko"
    model = _data_attribute(tree, "data-marketing-code")
    merged.model_strings = [model] if model else merged.model_strings
    ean = re.sub(r"\D", "", _data_attribute(tree, "data-ean"))
    merged.gtins = [g for g in dict.fromkeys([ean, *merged.gtins]) if is_valid_gtin(g)]
    crumbs: list[str] = []
    for crumb in merged.breadcrumbs:
        if crumb not in SKIPPED_CRUMBS and crumb not in merged.model_strings and crumb not in crumbs:
            crumbs.append(crumb)
    merged.breadcrumbs = crumbs
    merged.page_text = " ".join(
        [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
    ).strip()
    return merged


class BekoAdapter(SiteAdapter):
    domain = "beko.com"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        return self.matches(url) and PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        page = await fetch.fetch(FetchRequest(url=search_url(model.core)))
        tree = parse_html(page.body) if page.ok else None
        hits: list[SearchHit] = []
        cards = tree.cssselect("a.link[href]") if tree is not None else []
        for rank, card in enumerate(cards, start=1):
            url = urljoin(HOST, str(card.get("href")))
            codes = [_text(n) for n in card.cssselect(".ProductCardSearch__model")]
            names = [_text(n) for n in card.cssselect(".ProductCardSearch__desc")]
            if not codes or not self.is_product_url(url) or not self.mentions(model, codes[0]):
                continue
            title = " ".join([codes[0], *names[:1]])
            hits.append(self.hit(url=url, title=title, rank=rank, snippet=codes[0]))
            if len(hits) >= MAX_SEARCH_HITS:
                break
        return hits

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, page.body) if page.ok else None
        return record if record is not None else await super().extract(url, page, fetch)


ADAPTER = BekoAdapter()
