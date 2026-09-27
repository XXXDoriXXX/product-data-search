import json
import re
from typing import Any, ClassVar
from urllib.parse import urlencode, urlsplit

from pds.domain import (
    Availability,
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    OfferData,
    ReviewData,
    SearchHit,
    SpecItem,
)
from pds.extract.structured import merge_records, parse_html, record_from_json_ld
from pds.extract.values import parse_date, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter

HOST = "https://hotline.ua"
SEARCH_URL = "https://hotline.ua/ua/sr/"
PRODUCT_PATH_RE = re.compile(r"^/(?:ua/)?([a-z0-9_]+-[a-z0-9_-]+)/([a-z0-9][a-z0-9_-]*)/?$")
NUXT_START_TEMPLATE = r"window\.{name}\s*=\s*\(function\(([^)]*)\)\s*\{{"
IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
NUMBER_RE = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
MAX_SEARCH_HITS = 10
SKIPPED_VALUE_TYPES = frozenset({"vendor", "siteVendor"})
JS_CONSTANTS: dict[str, Any] = {"true": True, "false": False, "null": None, "undefined": None}


class _Ref:
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name


class _JsParser:
    def __init__(self, text: str, pos: int) -> None:
        self.text = text
        self.pos = pos

    def peek(self) -> str:
        while self.pos < len(self.text) and self.text[self.pos] in " \t\r\n":
            self.pos += 1
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def eat(self, token: str) -> None:
        self.peek()
        if not self.text.startswith(token, self.pos):
            raise ValueError(f"expected {token!r} at {self.pos}")
        self.pos += len(token)

    def match(self, pattern: re.Pattern[str]) -> str:
        self.peek()
        found = pattern.match(self.text, self.pos)
        if found is None:
            raise ValueError(f"unexpected token at {self.pos}")
        self.pos = found.end()
        return found.group(0)

    def items(self, close: str) -> list[Any]:
        values: list[Any] = []
        while self.peek() != close:
            values.append(self.value())
            if self.peek() == ",":
                self.pos += 1
        self.pos += 1
        return values

    def key(self) -> str:
        char = self.peek()
        if char == '"':
            return str(self.value())
        if char.isdigit():
            return self.match(NUMBER_RE)
        return self.match(IDENT_RE)

    def value(self) -> Any:
        char = self.peek()
        if char == "{":
            self.pos += 1
            obj: dict[str, Any] = {}
            while self.peek() != "}":
                name = self.key()
                self.eat(":")
                obj[name] = self.value()
                if self.peek() == ",":
                    self.pos += 1
            self.pos += 1
            return obj
        if char == "[":
            self.pos += 1
            return self.items("]")
        if char == '"':
            token = self.match(STRING_RE)[1:-1]
            token = re.sub(r"\\x([0-9a-fA-F]{2})", r"\\u00\1", token).replace("\\'", "'")
            return json.loads(f'"{token}"', strict=False)
        if char == "!":
            self.pos += 1
            return not self.value()
        if char.isdigit() or char in "-.":
            number = self.match(NUMBER_RE)
            return float(number) if any(c in number for c in ".eE") else int(number)
        name = self.match(IDENT_RE)
        if name in JS_CONSTANTS:
            return JS_CONSTANTS[name]
        if name == "void":
            self.value()
            return None
        if name == "new":
            if self.match(IDENT_RE) != "Date":
                raise ValueError(f"unsupported constructor at {self.pos}")
            self.eat("(")
            args = self.items(")")
            return args[0] if args else None
        if name == "Object" and self.text.startswith(".create(", self.pos):
            self.pos += len(".create(")
            self.items(")")
            return {}
        if name == "Array" and self.peek() == "(":
            self.pos += 1
            size = self.items(")")
            return [None] * int(size[0]) if size else []
        return _Ref(name)


def _resolve(value: Any, env: dict[str, Any], seen: set[int]) -> Any:
    if isinstance(value, _Ref):
        return env.get(value.name)
    if id(value) in seen:
        return value
    if isinstance(value, dict):
        seen.add(id(value))
        for k, v in value.items():
            value[k] = _resolve(v, env, seen)
    elif isinstance(value, list):
        seen.add(id(value))
        for i, v in enumerate(value):
            value[i] = _resolve(v, env, seen)
    return value


def _parse_nuxt(html: str, start: re.Match[str]) -> Any:
    params = [p.strip() for p in start.group(1).split(",") if p.strip()]
    parser = _JsParser(html, start.end())
    assignments: list[tuple[str, list[Any], Any]] = []
    while True:
        parser.peek()
        if html.startswith("return", parser.pos):
            parser.pos += len("return")
            break
        target = parser.match(IDENT_RE)
        path: list[Any] = []
        while parser.peek() in ("[", "."):
            if html[parser.pos] == "[":
                parser.pos += 1
                path.append(parser.value())
                parser.eat("]")
            else:
                parser.pos += 1
                path.append(parser.match(IDENT_RE))
        parser.eat("=")
        assignments.append((target, path, parser.value()))
        if parser.peek() == ";":
            parser.pos += 1
    result = parser.value()
    if parser.peek() == ";":
        parser.pos += 1
    parser.eat("}")
    parser.eat("(")
    env = dict(zip(params, parser.items(")"), strict=False))
    seen: set[int] = set()
    for name, path, raw in assignments:
        holder: Any = env.get(name)
        for step in path[:-1]:
            holder = holder[step]
        holder[path[-1]] = _resolve(raw, env, seen)
    return _resolve(result, env, seen)


def nuxt_state(html: str, global_name: str = "__NUXT__") -> dict[str, Any] | None:
    start = re.search(NUXT_START_TEMPLATE.format(name=re.escape(global_name)), html)
    if start is None:
        return None
    try:
        data = _parse_nuxt(html, start)
    except (ValueError, IndexError, KeyError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def product_path(url: str) -> tuple[str, str] | None:
    match = PRODUCT_PATH_RE.match(urlsplit(url).path)
    return (match.group(1), match.group(2)) if match else None


def canonical_url(url: str) -> str:
    path = product_path(url)
    return f"{HOST}/ua/{path[0]}/{path[1]}/" if path else url


def search_url(query: str) -> str:
    return f"{SEARCH_URL}?{urlencode({'q': query})}"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _nodes(connection: Any) -> list[dict[str, Any]]:
    edges = connection.get("edges") if isinstance(connection, dict) else connection
    return [_dict(e.get("node")) for e in edges or [] if isinstance(e, dict) and e.get("node")]


def _positive(value: Any) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if number > 0 else None


def _text(value: Any) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", str(value or "")).split())


def parse_specs(product: dict[str, Any]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    group: str | None = None
    for node in _nodes(product.get("productValues")):
        title = _text(node.get("title"))
        if node.get("isHeader"):
            group = title.lstrip("#").strip() or None
            continue
        value = _text(node.get("value"))
        if not title or not value or node.get("type") in SKIPPED_VALUE_TYPES:
            continue
        specs.append(SpecItem(label=title, value=value, group=group, snippet=f"{title}: {value}"[:300]))
    return specs


def parse_offers(product: dict[str, Any], url: str) -> list[OfferData]:
    offers: list[OfferData] = []
    for node in _nodes(product.get("offers")):
        price = parse_price(node.get("price"))
        if price is None or node.get("visible") is False:
            continue
        delivery = _dict(node.get("delivery")).get("name")
        offers.append(
            OfferData(
                price=price,
                currency="UAH",
                availability=Availability.IN_STOCK,
                shop=_text(node.get("firmTitle")) or None,
                condition="new" if node.get("conditionId") in (0, None) else "used",
                url=url,
                snippet=(
                    f"firm={node.get('firmTitle')}; price={node.get('price')}; "
                    f"condition={node.get('condition')}; delivery={delivery}; shipping={node.get('shipping')}"
                )[:500],
            )
        )
    return offers


def parse_reviews(product: dict[str, Any]) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for node in _nodes(product.get("userReviews")):
        parts = [_text(node.get("reviewComment"))]
        if node.get("strengths"):
            parts.append(f"Переваги: {_text(node['strengths'])}")
        if node.get("weaknesses"):
            parts.append(f"Недоліки: {_text(node['weaknesses'])}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        rating = _positive(node.get("averageRating"))
        reviews.append(
            ReviewData(
                text=text,
                rating=rating / 10 if rating else None,
                best_rating=5.0,
                published_at=parse_date(node.get("createdAt")),
            )
        )
    return reviews


def parse_product(url: str, state: dict[str, Any]) -> ExtractedRecord | None:
    product = _dict(state.get("product"))
    if not product.get("_id") or not product.get("title"):
        return None
    brand = _text(_dict(product.get("vendor")).get("title")) or None
    title = " ".join(p for p in (brand, _text(product.get("title"))) if p)
    crumbs = [
        _text(c.get("title"))
        for c in _dict(state.get("breadcrumbs")).get("crumbs") or []
        if isinstance(c, dict) and c.get("title")
    ]
    specs = parse_specs(product)
    barcode = re.sub(r"\D", "", str(product.get("barcode") or ""))
    rating = _positive(product.get("rating"))
    short = [_text(s) for s in product.get("techShortSpecifications") or [] if _text(s)]
    kind = _text(product.get("type"))
    return ExtractedRecord(
        url=url,
        domain="hotline.ua",
        extractor="adapter:hotline:json",
        title=title,
        brand=brand,
        gtins=[barcode] if len(barcode) in (8, 12, 13, 14) else [],
        breadcrumbs=crumbs,
        specs=specs,
        offers=parse_offers(product, canonical_url(url)),
        reviews=parse_reviews(product),
        rating_value=rating / 10 if rating else None,
        description=_text(product.get("fullDescription")) or "; ".join(short) or None,
        page_text=" ".join([kind, title, *crumbs, *(f"{s.label}: {s.value}" for s in specs)]).strip(),
    )


class HotlineAdapter(SiteAdapter):
    domain = "hotline.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset(
        {Intent.SPECS, Intent.OFFERS, Intent.REVIEWS, Intent.ALL}
    )

    def is_product_url(self, url: str) -> bool:
        return product_path(url) is not None

    def product_request(self, url: str) -> FetchRequest:
        return FetchRequest(url=canonical_url(url))

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        page = await fetch.fetch(FetchRequest(url=search_url(model.core)))
        state = nuxt_state(page.body) if page.ok else None
        found = _dict(_dict((state or {}).get("state")).get("sr")).get("productsSearch") or []
        hits: list[SearchHit] = []
        for rank, item in enumerate(found, start=1):
            if not isinstance(item, dict) or not item.get("url"):
                continue
            brand = _text(_dict(item.get("vendor")).get("title"))
            title = " ".join(p for p in (brand, _text(item.get("title"))) if p)
            if not self.mentions(model, title):
                continue
            short = "; ".join(_text(s) for s in item.get("techShortSpecifications") or [] if _text(s))
            hits.append(
                self.hit(
                    url=canonical_url(f"{HOST}{item['url']}"),
                    title=title,
                    rank=rank,
                    snippet=short,
                    price=item.get("minPrice"),
                )
            )
            if len(hits) >= MAX_SEARCH_HITS:
                break
        return hits

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        state = nuxt_state(page.body) if page.ok else None
        record = parse_product(url, _dict((state or {}).get("state")))
        if record is None:
            return await super().extract(url, page, fetch)
        tree = parse_html(page.body)
        json_ld = record_from_json_ld(tree, url) if tree is not None else None
        return merge_records(record, json_ld) if json_ld is not None else record


ADAPTER = HotlineAdapter()
