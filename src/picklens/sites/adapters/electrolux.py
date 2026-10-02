import re
from typing import Any, ClassVar
from urllib.parse import urlsplit

from lxml.html import HtmlElement

from picklens.domain import (
    Availability,
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    OfferData,
    SpecItem,
)
from picklens.extract.values import parse_price
from picklens.fetch.base import FetchClient
from picklens.identity.gtin import is_valid_gtin
from picklens.sites.base import SiteAdapter, html_record, load_json, with_specs

HOST = "https://www.electrolux.ua"
OCC_PRODUCT_URL = HOST + "/external/commerce/ccv2/occ/UKR-ELX/products/{code}?fields=DEFAULT&lang=uk"
SHOP = "Electrolux"
BARCODE_LABEL = "Штрих-код"
PNC_LABEL = "Номер продукту (PNC)"
PRODUCT_PATH_RE = re.compile(
    r"^/ua/(?!local/)(?!.*/accessories/)(?:[a-z0-9-]+/){2,}([a-z]{2,}\d[a-z0-9]{3,})/?$"
)
MODEL_ID_RE = re.compile(r'"modelId":"([^"]+)"')
PRODUCT_CODE_RE = re.compile(r'"productCode":"(\d{9})"')
CATEGORY_RE = re.compile(r'"@type":"Product"[^<]*?"category":"([^"]+)"')
OVERVIEW_PREFIX = "Огляд категорії "
JSON_HEADERS = {"Accept": "application/json"}
STOCK = {
    "inStock": Availability.IN_STOCK,
    "lowStock": Availability.IN_STOCK,
    "outOfStock": Availability.OUT_OF_STOCK,
}


def occ_product_url(code: str) -> str:
    return OCC_PRODUCT_URL.format(code=code)


def _text(node: HtmlElement) -> str:
    return " ".join(node.text_content().split())


def parse_specs(tree: HtmlElement) -> list[SpecItem]:
    specs: list[SpecItem] = []
    seen: set[tuple[str, str]] = set()
    for wrapper in tree.cssselect(".full-specifications__wrapper"):
        heads = wrapper.cssselect(".full-specifications__title")
        group = _text(heads[0]) if heads else None
        for item in wrapper.cssselect(".full-specifications__item"):
            text = _text(item)
            label, separator, value = text.partition(": ")
            label, value = label.strip(), value.strip()
            if not separator or not label or not value or (label, value) in seen:
                continue
            seen.add((label, value))
            specs.append(SpecItem(label=label, value=value, group=group or None, snippet=text[:300]))
    return specs


def parse_breadcrumbs(tree: HtmlElement, url: str) -> list[str]:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    names: list[str] = []
    for end in range(2, len(parts)):
        links = tree.cssselect(f'a[href="/{"/".join(parts[:end])}/"]')
        name = " ".join(str(links[0].get("aria-label") or links[0].text_content()).split()) if links else ""
        name = name.removeprefix(OVERVIEW_PREFIX).strip()
        if name and name not in names:
            names.append(name)
    return names


def _meta(tree: HtmlElement, prop: str) -> str | None:
    found = tree.cssselect(f'meta[property="{prop}"]')
    content = " ".join(str(found[0].get("content") or "").split()) if found else ""
    return content or None


def parse_product(url: str, body: str) -> ExtractedRecord | None:
    record, tree = html_record(url, body)
    if tree is None:
        return None
    specs = parse_specs(tree)
    if not specs:
        return None
    merged = with_specs(record, url, specs, "adapter:electrolux:css")
    merged.specs = specs
    model_match = MODEL_ID_RE.search(body)
    model = model_match.group(1).strip() if model_match else ""
    merged.model_strings = [model] if model else []
    merged.title = _meta(tree, "og:title") or merged.title
    merged.brand = merged.brand or "Electrolux"
    category = CATEGORY_RE.search(body)
    merged.breadcrumbs = parse_breadcrumbs(tree, url) or ([category.group(1)] if category else [])
    barcodes = [re.sub(r"\D", "", s.value) for s in specs if s.label == BARCODE_LABEL]
    merged.gtins = [g for g in dict.fromkeys([*barcodes, *merged.gtins]) if is_valid_gtin(g)]
    merged.page_text = " ".join(
        [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
    ).strip()
    return merged


def product_code(body: str, record: ExtractedRecord) -> str | None:
    pnc = [re.sub(r"\D", "", s.value) for s in record.specs if s.label == PNC_LABEL]
    if pnc and len(pnc[0]) == 9:
        return pnc[0]
    match = PRODUCT_CODE_RE.search(body)
    return match.group(1) if match else None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def parse_offer(url: str, payload: dict[str, Any]) -> OfferData | None:
    price_info = _dict(payload.get("price"))
    stock_info = _dict(payload.get("stock"))
    price = parse_price(price_info.get("value"))
    status = str(stock_info.get("stockLevelStatus") or "")
    if price is None and status not in STOCK:
        return None
    return OfferData(
        price=price,
        currency=str(price_info.get("currencyIso") or "UAH"),
        availability=STOCK.get(status, Availability.UNKNOWN),
        shop=SHOP,
        condition="new",
        url=url,
        snippet=f"price={price_info.get('value')}; stockLevelStatus={status}",
    )


class ElectroluxAdapter(SiteAdapter):
    domain = "electrolux.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.OFFERS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        return self.matches(url) and PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, page.body) if page.ok else None
        if record is None:
            return await super().extract(url, page, fetch)
        code = product_code(page.body, record)
        if code is None:
            return record
        result = await fetch.fetch(FetchRequest(url=occ_product_url(code), headers=JSON_HEADERS, max_level=1))
        payload = load_json(result.body) if result.ok else None
        offer = parse_offer(url, payload) if isinstance(payload, dict) else None
        if offer is not None:
            record.offers = [offer]
        return record


ADAPTER = ElectroluxAdapter()
