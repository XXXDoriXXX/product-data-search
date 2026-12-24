import json
import re
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

from pds.domain import (
    Availability,
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    Listing,
    OfferData,
    ReviewData,
    SearchHit,
    SpecItem,
)
from pds.extract.values import availability_from, image_address, parse_date, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, readable

BASE_URL = "https://epicentrk.ua"
SEARCH_URL = "https://epicentrk.ua/ua/search/"
SEARCH_LIMIT = 10
MAX_UNIT_LENGTH = 12
SHOP_NAME = "Епіцентр К"
MARKETPLACE_SHOP = "Маркетплейс Епіцентр К"
MARKETPLACE_SELLER = "mplc"
MAX_DETAILS = 4
USED_RE = re.compile(r"вжив|б/у|уцін|уцен", re.I)
PLACEHOLDER_MARK = "{lang}"
NUXT_MARKER = "window.__NUXT__="
PRODUCT_PATH_RE = re.compile(r"^/(?:ua/)?shop/[a-z0-9_-]+\.html$")
IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*")
NUMBER_RE = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"', re.S)
TAG_RE = re.compile(r"<[^>]+>")
LITERALS: dict[str, Any] = {"true": True, "false": False, "null": None, "undefined": None}
NOT_NEW_PREFIXES = ("вітрина", "витрина", "уцінка", "уценка")
AVAILABILITY_CODES = {
    100: Availability.IN_STOCK,
    350: Availability.OUT_OF_STOCK,
    400: Availability.OUT_OF_STOCK,
}


class NuxtSyntaxError(ValueError):
    pass


class NuxtParser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.pos = 0
        self.scope: dict[str, Any] = {}

    def fail(self) -> NuxtSyntaxError:
        return NuxtSyntaxError(f"unexpected input at {self.pos}: {self.text[self.pos : self.pos + 40]!r}")

    def skip(self) -> None:
        while self.pos < len(self.text) and self.text[self.pos] in " \t\r\n":
            self.pos += 1

    def peek(self) -> str:
        self.skip()
        return self.text[self.pos] if self.pos < len(self.text) else ""

    def expect(self, token: str) -> None:
        if not self.accept(token):
            raise self.fail()

    def accept(self, token: str) -> bool:
        self.skip()
        if self.text.startswith(token, self.pos):
            self.pos += len(token)
            return True
        return False

    def ident(self) -> str:
        self.skip()
        match = IDENT_RE.match(self.text, self.pos)
        if not match:
            raise self.fail()
        self.pos = match.end()
        return match.group(0)

    def string(self) -> str:
        match = STRING_RE.match(self.text, self.pos)
        if not match:
            raise self.fail()
        self.pos = match.end()
        return str(json.loads(match.group(0), strict=False))

    def number(self) -> int | float | None:
        match = NUMBER_RE.match(self.text, self.pos)
        if not match:
            return None
        self.pos = match.end()
        raw = match.group(0)
        return float(raw) if any(c in raw for c in ".eE") else int(raw)

    def items(self, close: str) -> list[Any]:
        result: list[Any] = []
        while not self.accept(close):
            result.append(self.value())
            self.accept(",")
        return result

    def value(self) -> Any:
        char = self.peek()
        if char == "{":
            return self.object()
        if char == "[":
            self.expect("[")
            return self.items("]")
        if char == '"':
            return self.string()
        number = self.number()
        if number is not None:
            return number
        name = self.ident()
        if name == "void":
            self.value()
            return None
        if name == "new":
            return self.value()
        if self.accept("("):
            args = self.items(")")
            if name == "Array" and len(args) == 1 and isinstance(args[0], int):
                return [None] * args[0]
            return args if name == "Array" else (args[0] if args else None)
        if name in LITERALS:
            return LITERALS[name]
        return self.scope.get(name)

    def key(self) -> str:
        if self.peek() == '"':
            return self.string()
        number = NUMBER_RE.match(self.text, self.pos)
        if number:
            self.pos = number.end()
            return number.group(0)
        return self.ident()

    def object(self) -> dict[str, Any]:
        self.expect("{")
        result: dict[str, Any] = {}
        while not self.accept("}"):
            key = self.key()
            self.expect(":")
            result[key] = self.value()
            self.accept(",")
        return result

    def assignment(self) -> None:
        target: Any = self.scope.get(self.ident())
        keys: list[Any] = []
        while self.peek() in ("[", "."):
            if self.accept("."):
                keys.append(self.ident())
                continue
            self.expect("[")
            keys.append(self.value())
            self.expect("]")
        self.expect("=")
        value = self.value()
        self.accept(";")
        if not keys:
            raise self.fail()
        for key in keys[:-1]:
            target = target[key]
        last = keys[-1]
        if isinstance(target, list) and isinstance(last, int):
            target.extend([None] * (last + 1 - len(target)))
            target[last] = value
        elif isinstance(target, dict):
            target[str(last)] = value
        else:
            raise self.fail()

    def skip_block(self) -> int:
        depth = 1
        while depth:
            if self.pos >= len(self.text):
                raise self.fail()
            char = self.text[self.pos]
            if char == '"':
                match = STRING_RE.match(self.text, self.pos)
                if not match:
                    raise self.fail()
                self.pos = match.end()
                continue
            depth += {"{": 1, "}": -1}.get(char, 0)
            self.pos += 1
        return self.pos - 1

    def parse(self) -> Any:
        self.expect("(")
        self.expect("function")
        self.expect("(")
        params: list[str] = []
        while not self.accept(")"):
            params.append(self.ident())
            self.accept(",")
        self.expect("{")
        body_start = self.pos
        body_end = self.skip_block()
        self.accept(")")
        self.expect("(")
        args = self.items(")")
        self.scope = dict(zip(params, args, strict=False))
        self.text, self.pos = self.text[:body_end], body_start
        while not self.accept("return"):
            self.assignment()
        return self.value()


def nuxt_state(body: str) -> dict[str, Any] | None:
    start = body.find(NUXT_MARKER)
    if start < 0:
        return None
    try:
        state = NuxtParser(body[start + len(NUXT_MARKER) :]).parse()
    except (IndexError, KeyError, TypeError, ValueError, RecursionError):
        return None
    return state if isinstance(state, dict) else None


def search_url(query: str) -> str:
    return f"{SEARCH_URL}?q={quote(query, safe='')}"


def ua_url(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path if parts.path.startswith("/ua/") else f"/ua{parts.path}"
    return f"{BASE_URL}{path}"


def _dig(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def product_params(state: dict[str, Any]) -> dict[str, Any] | None:
    params = _dig(state, "state", "pages", "shop", "product", "params")
    return params if isinstance(params, dict) and params.get("name") else None


def _clean(value: object) -> str:
    return " ".join(str(value if value is not None else "").split())


def parse_properties(groups: list[dict[str, Any]]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    for group in groups:
        for prop in group.get("properties") or []:
            label = _clean(prop.get("name"))
            values = [_clean(v.get("value")) for v in prop.get("values") or [] if isinstance(v, dict)]
            values = [v for v in values if v]
            if not label or not values:
                continue
            hint = _clean(prop.get("hint"))
            unit = hint if len(hint) <= MAX_UNIT_LENGTH else ""
            value = ", ".join(values) + (f" {unit}" if unit else "")
            specs.append(
                SpecItem(
                    label=label,
                    value=value,
                    group=_clean(group.get("name")) or None,
                    snippet=f"{label}: {value}"[:300],
                )
            )
    return specs


def parse_reviews(items: list[dict[str, Any]]) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") != "review":
            continue
        parts = [str(item.get("message") or "").strip()]
        if item.get("benefits"):
            parts.append(f"Переваги: {str(item['benefits']).strip()}")
        if item.get("disadvantages"):
            parts.append(f"Недоліки: {str(item['disadvantages']).strip()}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        rating = item.get("rating")
        reviews.append(
            ReviewData(
                text=text,
                rating=float(rating) if rating not in (None, "", "0", 0) else None,
                best_rating=5.0,
                published_at=parse_date(item.get("create")),
            )
        )
    return reviews


def is_not_new(title: str) -> bool:
    return title.strip().lower().startswith(NOT_NEW_PREFIXES)


def availability(status: object) -> Availability:
    if not isinstance(status, dict):
        return Availability.UNKNOWN
    code = status.get("code")
    known = AVAILABILITY_CODES.get(code) if isinstance(code, int) else None
    return known or availability_from(status.get("name"))


def product_offer(url: str, params: dict[str, Any], title: str) -> OfferData:
    status = params.get("availabilityStatus") or {}
    seller = _clean(_dig(params, "seller", "name"))
    return OfferData(
        price=parse_price(params.get("price")),
        currency="UAH",
        availability=availability(status),
        shop=SHOP_NAME if not seller or "Епіцентр" in seller else seller,
        condition="used" if is_not_new(title) else "new",
        url=url,
        snippet=(
            f"price={params.get('price')}; oldPrice={params.get('oldPrice')}; "
            f"availability={_dig(status, 'code')} {_dig(status, 'name')}; seller={seller}"
        ),
    )


def listing_condition(title: str) -> str:
    return "used" if is_not_new(title) or USED_RE.search(title) else "new"


def listing_details(item: dict[str, Any]) -> str:
    facts: list[str] = []
    for prop in item.get("properties") or []:
        if isinstance(prop, dict) and prop.get("name") and prop.get("values"):
            facts.append(f"{_clean(prop['name'])}: {_clean(prop['values'])}")
    return "; ".join(facts[:MAX_DETAILS])


def listing_rating(item: dict[str, Any]) -> tuple[float | None, int | None]:
    rating, count = item.get("rating"), item.get("commentsCount")
    return (float(rating), int(count)) if rating and count else (None, None)


def search_listing(item: dict[str, Any]) -> Listing | None:
    title = _clean(item.get("nameUa") or item.get("name"))
    if not item.get("url") or not title:
        return None
    rating, rating_count = listing_rating(item)
    return Listing(
        title=title,
        url=ua_url(str(item["url"])),
        domain="epicentrk.ua",
        shop=MARKETPLACE_SHOP if item.get("seller") == MARKETPLACE_SELLER else SHOP_NAME,
        price=parse_price(item.get("price")),
        rating=rating,
        rating_count=rating_count,
        availability=availability(item.get("availabilityStatus")),
        condition=listing_condition(title),
        details=listing_details(item),
        image_url=image_address(item.get("images")) or image_address(item.get("img")),
    )


def product_listing(url: str, params: dict[str, Any]) -> Listing:
    title = _clean(params.get("nameUa") or params.get("name"))
    offer = product_offer(url, params, title)
    rating, rating_count = listing_rating(params)
    return Listing(
        title=title,
        url=url,
        domain="epicentrk.ua",
        shop=offer.shop or SHOP_NAME,
        price=offer.price,
        rating=rating,
        rating_count=rating_count,
        availability=offer.availability,
        condition=listing_condition(title),
        details=listing_details(params),
        image_url=image_address(params.get("images")) or image_address(params.get("img")),
    )


def brand_name(params: dict[str, Any]) -> str | None:
    name = _clean(_dig(params, "brand", "name"))
    return name if name and PLACEHOLDER_MARK not in name else None


def parse_state(url: str, state: dict[str, Any]) -> ExtractedRecord | None:
    params = product_params(state)
    if params is None:
        return None
    title = _clean(params.get("nameUa") or params.get("name"))
    crumbs = _dig(state, "state", "breadcrumbs") or params.get("breadcrumbs") or []
    breadcrumbs = [_clean(c.get("name")) for c in crumbs if isinstance(c, dict) and c.get("name")]
    specs = parse_properties(_dig(params, "properties", "table") or [])
    reviews_state = _dig(state, "state", "pages", "shop", "product", "reviews") or {}
    rating = params.get("rating")
    count = _dig(reviews_state, "main", "review_count") or params.get("commentsCount")
    description = _clean(TAG_RE.sub(" ", str(params.get("description") or "")))
    return ExtractedRecord(
        url=url,
        domain="epicentrk.ua",
        extractor="adapter:epicentrk:json",
        title=title,
        brand=brand_name(params),
        breadcrumbs=breadcrumbs,
        specs=specs,
        offers=[product_offer(url, params, title)],
        reviews=parse_reviews(_dig(reviews_state, "review", "items") or []),
        rating_value=float(rating) if rating not in (None, "", 0, "0") else None,
        rating_count=int(count) if count else None,
        description=description[:2000] or None,
        page_text=" ".join([title, *breadcrumbs, *(f"{s.label}: {s.value}" for s in specs)]),
    )


class EpicentrkAdapter(SiteAdapter):
    domain = "epicentrk.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset(
        {Intent.SPECS, Intent.OFFERS, Intent.REVIEWS, Intent.ALL}
    )
    supports_keywords: ClassVar[bool] = True

    def is_product_url(self, url: str) -> bool:
        return PRODUCT_PATH_RE.match(urlsplit(url).path) is not None

    def product_request(self, url: str) -> FetchRequest:
        return FetchRequest(url=url, max_level=1)

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        result = await fetch.fetch(FetchRequest(url=search_url(model.core), max_level=1))
        state = readable(nuxt_state(result.body) if result.ok else None, result)
        if state is None:
            return []
        params = product_params(state)
        if params is not None:
            title = _clean(params.get("nameUa") or params.get("name"))
            if not self.mentions(model, title):
                return []
            url = result.final_url if self.is_product_url(result.final_url) else ua_url(str(params["url"]))
            return [self.hit(url=url, title=title, rank=1, price=params.get("price"))]
        hits: list[SearchHit] = []
        items = _dig(state, "state", "products", "products") or []
        for rank, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            title = _clean(item.get("nameUa") or item.get("name"))
            if not item.get("url") or not self.mentions(model, title):
                continue
            hits.append(
                self.hit(url=ua_url(str(item["url"])), title=title, rank=rank, price=item.get("price"))
            )
        return hits[:SEARCH_LIMIT]

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        result = await fetch.fetch(FetchRequest(url=search_url(text), max_level=1))
        state = readable(nuxt_state(result.body) if result.ok else None, result)
        if state is None:
            return []
        params = product_params(state)
        if params is not None:
            url = result.final_url if self.is_product_url(result.final_url) else ua_url(str(params["url"]))
            return [product_listing(url, params)]
        listings: list[Listing] = []
        for item in _dig(state, "state", "products", "products") or []:
            listing = search_listing(item) if isinstance(item, dict) else None
            if listing is not None:
                listings.append(listing)
        return listings[:limit]

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        state = nuxt_state(page.body) if page.ok else None
        record = parse_state(url, state) if state else None
        if record is None:
            return await super().extract(url, page, fetch)
        return record


ADAPTER = EpicentrkAdapter()
