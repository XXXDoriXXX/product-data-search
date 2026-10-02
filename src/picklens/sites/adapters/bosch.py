import json
import re
from typing import Any, ClassVar
from urllib.parse import urlsplit

from picklens.domain import (
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    SearchHit,
    SpecItem,
)
from picklens.extract.structured import json_ld_nodes, parse_html
from picklens.fetch.base import FetchClient
from picklens.identity.normalizer import ModelId
from picklens.sites.base import SiteAdapter, html_record, with_specs

HOST = "https://www.bosch-home.ua"
CATEGORIES = (
    "holodylnyky-ta-morozylni-kamery",
    "pralni-mashyny-ta-sushylni-mashyny",
    "posudomyini-mashyny",
    "pryhotuvannia-ta-zapikannia",
    "pylososy",
)
MODEL_SEGMENT = r"[A-Z0-9][A-Z0-9-]{4,}"
PRODUCT_PATH_RE = re.compile(
    rf"^/uk/mkt-product/(?:(?:{'|'.join(CATEGORIES)})/(?:[a-z0-9-]+/)*)?{MODEL_SEGMENT}$"
)
FLIGHT_RE = re.compile(r"self\.__next_f\.push\(\[1,(\".*?\")\]\)</script>", re.S)
FOOTNOTE_RE = re.compile(r"[\s*¹²³⁴⁵⁶⁷⁸⁹⁰]+$")
BOOLEAN_PREFIX = "specifications.translatedBoolean."
OVERVIEW_GROUP = "Технічний огляд"
LIST_GROUP = "Специфікації"
MAX_LABEL = 80
DECODER = json.JSONDecoder()


def short_url(model: ModelId) -> str:
    return f"{HOST}/uk/mkt-product/{model.core}"


def flight_text(body: str) -> str:
    parts: list[str] = []
    for match in FLIGHT_RE.finditer(body):
        try:
            parts.append(json.loads(match.group(1)))
        except json.JSONDecodeError:
            continue
    return "".join(parts)


def _decode_after(text: str, key: str, start: str) -> Any:
    index = text.find(f'"{key}":{start}')
    if index < 0:
        return None
    try:
        value, _ = DECODER.raw_decode(text, index + len(key) + 3)
    except json.JSONDecodeError:
        return None
    return value


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


def _text_of(field: object) -> str:
    return _clean(field.get("text")) if isinstance(field, dict) else ""


def _booleans(flight: str) -> dict[str, str]:
    found = _decode_after(flight, "translatedBoolean", "{")
    return {str(k): str(v) for k, v in found.items()} if isinstance(found, dict) else {}


def _value(entry: dict[str, Any], booleans: dict[str, str]) -> str:
    text = _text_of(entry.get("value"))
    if text.startswith(BOOLEAN_PREFIX):
        key = text.removeprefix(BOOLEAN_PREFIX)
        text = booleans.get(key) or {"yes": "Так", "no": "Ні"}.get(key, key)
    unit = _clean(entry.get("unit"))
    return f"{text} {unit}".strip() if text and unit else text


def _item(label: str, value: str, group: str) -> SpecItem:
    return SpecItem(label=label, value=value, group=group, snippet=f"{label}: {value}"[:300])


def overview_specs(flight: str, booleans: dict[str, str]) -> list[SpecItem]:
    entries = _decode_after(flight, "overviewSpecifications", "[")
    items: list[SpecItem] = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        label = FOOTNOTE_RE.sub("", _text_of(entry.get("name")))
        value = _value(entry, booleans)
        if label and value:
            items.append(_item(label, value, OVERVIEW_GROUP))
    return items


def _split_line(line: str) -> tuple[str, str] | None:
    head, separator, tail = line.partition(":")
    label = FOOTNOTE_RE.sub("", head).strip()
    if not separator or not label or len(label) > MAX_LABEL:
        return None
    return label, tail.strip()


def list_specs(flight: str, booleans: dict[str, str]) -> list[SpecItem]:
    groups = _decode_after(flight, "specifications", '[{"name":')
    items: list[SpecItem] = []
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, dict):
            continue
        title = _clean(group.get("name")) or LIST_GROUP
        pending: str | None = None
        for entry in group.get("specifications") or []:
            if not isinstance(entry, dict):
                continue
            name = FOOTNOTE_RE.sub("", _text_of(entry.get("name")))
            value = _value(entry, booleans)
            if name and value:
                items.append(_item(name, value, title))
                continue
            if not value:
                continue
            if pending is not None:
                items.append(_item(pending, value, title))
                pending = None
                continue
            pair = _split_line(value)
            if pair is not None and not pair[1]:
                pending = pair[0]
            elif pair is not None:
                items.append(_item(pair[0], pair[1], title))
            else:
                items.append(_item(title, value, title))
    return items


def _product_node(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    for node in nodes:
        types = node.get("@type")
        if types == "Product" or (isinstance(types, list) and "Product" in types):
            return node
    return {}


def parse_product(url: str, body: str) -> ExtractedRecord | None:
    record, tree = html_record(url, body)
    if tree is None:
        return None
    flight = flight_text(body)
    booleans = _booleans(flight)
    specs = [*overview_specs(flight, booleans), *list_specs(flight, booleans)]
    if not specs:
        return None
    product = _product_node(json_ld_nodes(tree))
    merged = with_specs(record, url, specs, "adapter:bosch:json")
    merged.specs = specs
    merged.brand = "Bosch"
    mpn = _clean(product.get("mpn"))
    if mpn:
        merged.model_strings = [mpn]
    name = _clean(product.get("name"))
    if mpn and name:
        merged.title = f"Bosch {mpn} {name}"
    merged.breadcrumbs = [b for b in merged.breadcrumbs if b]
    merged.offers = [o for o in merged.offers if o.price is not None]
    merged.page_text = " ".join(
        [merged.title or "", *merged.breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]
    ).strip()
    return merged


class BoschAdapter(SiteAdapter):
    domain = "bosch-home.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.SPECS, Intent.ALL})

    def is_product_url(self, url: str) -> bool:
        return self.matches(url) and PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        url = short_url(model)
        page = await fetch.fetch(FetchRequest(url=url, max_level=1))
        tree = parse_html(page.body) if page.ok else None
        if tree is None:
            return []
        product = _product_node(json_ld_nodes(tree))
        mpn = _clean(product.get("mpn"))
        if not self.mentions(model, mpn):
            return []
        target = _clean(product.get("@id")) or page.final_url or url
        target = target if self.is_product_url(target) else url
        return [self.hit(url=target, title=f"Bosch {mpn} {_clean(product.get('name'))}".strip(), rank=1)]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        record = parse_product(url, page.body) if page.ok else None
        return record if record is not None else await super().extract(url, page, fetch)


ADAPTER = BoschAdapter()
