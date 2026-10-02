import html
import re
import string
from typing import Any, ClassVar
from urllib.parse import quote, urlsplit

from picklens.domain import (
    Availability,
    ExtractedRecord,
    FetchRequest,
    FetchResult,
    Intent,
    Listing,
    OfferData,
    SearchHit,
    SpecItem,
)
from picklens.extract.values import currency_from, parse_price
from picklens.fetch.base import FetchClient
from picklens.identity.normalizer import ModelId, find_model_in_text
from picklens.sites.base import SiteAdapter, load_json

API_BASE = "https://www.olx.ua/api/v1/offers"
SEARCH_LIMIT = 20
KEYWORD_PAGE_SIZE = 50
KEYWORD_MAX_ITEMS = 100
MAX_HITS = 20
SHOP_NAME = "OLX"
BASE62 = string.digits + string.ascii_lowercase + string.ascii_uppercase
SKU_RE = re.compile(r'"sku"\s*:\s*"(\d{6,})"')
OFFER_PATH_RE = re.compile(r"^/d/(?:uk/)?obyavlenie/[^/]*-ID([0-9A-Za-z]+)\.html$")
TAG_RE = re.compile(r"<[^>]+>")
PHONE_RE = re.compile(r"\+?\(?\d[\d\s\-()]{7,}\d")
MIN_PHONE_DIGITS = 10
PHONE_MASK = "[телефон приховано]"
ACCESSORY_RE = re.compile(r"(?:^|\s)(?:для|до|від|под|під|от|for|сумісн\w*|совместим\w*)(?:\s|$)", re.I)
ACCESSORY_WINDOW = 60
EXCLUDED_PARAMS = {"price", "state"}
STATE_CONDITION = {"used": "used", "new": "new"}
JSON_HEADERS = {"Accept": "application/json"}


def search_url(query: str) -> str:
    return f"{API_BASE}/?offset=0&limit={SEARCH_LIMIT}&query={quote(query, safe='')}"


def keyword_url(query: str, offset: int, limit: int) -> str:
    return f"{API_BASE}/?offset={offset}&limit={limit}&query={quote(query, safe='')}"


def offer_api_url(offer_id: int) -> str:
    return f"{API_BASE}/{offer_id}/"


def ad_code(url: str) -> str | None:
    match = OFFER_PATH_RE.match(urlsplit(url).path)
    return match.group(1) if match else None


def same_ad(requested: str, returned: str) -> bool:
    code = ad_code(requested)
    return code is not None and code == ad_code(returned)


def offer_id(url: str) -> int | None:
    match = OFFER_PATH_RE.match(urlsplit(url).path)
    if not match:
        return None
    value = 0
    for char in match.group(1):
        value = value * len(BASE62) + BASE62.index(char)
    return value


def _clean(value: object) -> str:
    return " ".join(str(value if value is not None else "").split())


def mask_phones(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        digits = sum(c.isdigit() for c in match.group(0))
        return PHONE_MASK if digits >= MIN_PHONE_DIGITS else match.group(0)

    return PHONE_RE.sub(replace, text)


def plain_description(value: object) -> str:
    return mask_phones(_clean(html.unescape(TAG_RE.sub(" ", str(value or "")))))


def _params(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [p for p in item.get("params") or [] if isinstance(p, dict) and p.get("key")]


def _param_value(param: dict[str, Any]) -> dict[str, Any]:
    value = param.get("value")
    return value if isinstance(value, dict) else {}


def price_param(item: dict[str, Any]) -> dict[str, Any]:
    return next((_param_value(p) for p in _params(item) if p["key"] == "price"), {})


def condition(item: dict[str, Any]) -> str:
    state = next((_param_value(p) for p in _params(item) if p["key"] == "state"), {})
    return STATE_CONDITION.get(str(state.get("key") or ""), "used")


def city(item: dict[str, Any]) -> str | None:
    name = _clean(((item.get("location") or {}).get("city") or {}).get("name"))
    return name or None


def brand(item: dict[str, Any]) -> str | None:
    for param in _params(item):
        key = str(param["key"])
        if key.endswith("manufacturers") or key in ("brand", "manufacturer"):
            label = _clean(_param_value(param).get("label"))
            if label:
                return label
    return None


def parse_params(item: dict[str, Any]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    for param in _params(item):
        if param["key"] in EXCLUDED_PARAMS:
            continue
        label = _clean(param.get("name"))
        value = _clean(_param_value(param).get("label"))
        if label and value:
            specs.append(SpecItem(label=label, value=value, snippet=f"{label}: {value}"[:300]))
    return specs


def offer(item: dict[str, Any]) -> OfferData:
    price = price_param(item)
    state = condition(item)
    return OfferData(
        price=parse_price(price.get("value")),
        currency=currency_from(price.get("currency")),
        availability=Availability.IN_STOCK if item.get("status") == "active" else Availability.OUT_OF_STOCK,
        shop=SHOP_NAME,
        condition=state,
        city=city(item),
        url=str(item.get("url") or ""),
        snippet=(
            f"price={price.get('label')}; negotiable={price.get('negotiable')}; condition={state}; "
            f"status={item.get('status')}; business={item.get('business')}"
        ),
    )


def parse_offer(url: str, item: dict[str, Any]) -> ExtractedRecord:
    title = _clean(item.get("title"))
    description = plain_description(item.get("description"))
    specs = parse_params(item)
    return ExtractedRecord(
        url=url,
        domain="olx.ua",
        extractor="adapter:olx:json",
        title=title,
        brand=brand(item),
        specs=specs,
        offers=[offer(item).model_copy(update={"url": url})],
        description=description[:2000] or None,
        page_text=" ".join([title, *(f"{s.label}: {s.value}" for s in specs), description]),
    )


def is_accessory(model: ModelId, text: str) -> bool:
    matches = find_model_in_text(model, text)
    if not matches:
        return False
    start = matches[0].start
    return ACCESSORY_RE.search(text[max(0, start - ACCESSORY_WINDOW) : start]) is not None


class OlxAdapter(SiteAdapter):
    domain = "olx.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset({Intent.USED, Intent.OFFERS})
    supports_keywords: ClassVar[bool] = True

    def is_product_url(self, url: str) -> bool:
        return offer_id(url) is not None

    def product_request(self, url: str) -> FetchRequest:
        oid = offer_id(url)
        if oid is None:
            return FetchRequest(url=url)
        return FetchRequest(url=offer_api_url(oid), headers=JSON_HEADERS, max_level=1)

    def relevant(self, model: ModelId, item: dict[str, Any]) -> bool:
        title = _clean(item.get("title"))
        if self.mentions(model, title):
            return not is_accessory(model, title)
        description = plain_description(item.get("description"))
        brand_in_title = bool(model.brand) and str(model.brand).lower() in title.lower()
        return brand_in_title and self.mentions(model, description) and not is_accessory(model, description)

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        result = await fetch.fetch(
            FetchRequest(url=search_url(model.core), headers=JSON_HEADERS, max_level=1)
        )
        payload = load_json(result.body) if result.ok else None
        items = payload.get("data") if isinstance(payload, dict) else None
        hits: list[SearchHit] = []
        seen: set[object] = set()
        for rank, item in enumerate(items or [], start=1):
            if not isinstance(item, dict) or not item.get("url") or item.get("id") in seen:
                continue
            seen.add(item.get("id"))
            if not self.relevant(model, item):
                continue
            price = price_param(item)
            label = next((_param_value(p).get("label") for p in _params(item) if p["key"] == "state"), None)
            hits.append(
                self.hit(
                    url=str(item["url"]),
                    title=_clean(item.get("title")),
                    rank=rank,
                    snippet="; ".join(s for s in (city(item), _clean(label)) if s),
                    price=price.get("value"),
                )
            )
        return hits[:MAX_HITS]

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        items: list[Any] = []
        for offset in range(0, min(limit, KEYWORD_MAX_ITEMS), KEYWORD_PAGE_SIZE):
            result = await fetch.fetch(
                FetchRequest(
                    url=keyword_url(text, offset, KEYWORD_PAGE_SIZE), headers=JSON_HEADERS, max_level=1
                )
            )
            payload = load_json(result.body) if result.ok else None
            page = payload.get("data") if isinstance(payload, dict) else None
            if not page:
                break
            items.extend(page)
            if len(page) < KEYWORD_PAGE_SIZE:
                break
        listings: list[Listing] = []
        seen: set[object] = set()
        for item in items:
            if not isinstance(item, dict) or not item.get("url") or item.get("id") in seen:
                continue
            seen.add(item.get("id"))
            data = offer(item)
            price = price_param(item)
            previous = parse_price(price.get("previous_value"))
            discounted = data.price is not None and previous is not None and previous > data.price
            listings.append(
                Listing(
                    title=_clean(item.get("title")),
                    url=str(item["url"]),
                    domain=self.domain,
                    shop=SHOP_NAME,
                    price=data.price,
                    currency=data.currency,
                    old_price=previous if discounted else None,
                    negotiable=bool(price.get("negotiable")) and data.price is not None,
                    availability=data.availability,
                    condition=data.condition,
                    city=data.city,
                    details="; ".join(f"{s.label}: {s.value}" for s in parse_params(item)[:4]),
                )
            )
        return listings[:limit]

    async def _offer(self, offer: int, fetch: FetchClient) -> dict[str, Any] | None:
        result = await fetch.fetch(FetchRequest(url=offer_api_url(offer), headers=JSON_HEADERS, max_level=1))
        payload = load_json(result.body) if result.ok else None
        item = payload.get("data") if isinstance(payload, dict) else None
        return item if isinstance(item, dict) and item.get("title") else None

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        payload = load_json(page.body) if page.ok else None
        item = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(item, dict) and item.get("title") and same_ad(url, str(item.get("url") or "")):
            return parse_offer(url, item)
        html = await fetch.fetch(FetchRequest(url=url))
        sku = SKU_RE.search(html.body) if html.ok else None
        if sku is not None:
            item = await self._offer(int(sku.group(1)), fetch)
            if item is not None and same_ad(url, str(item.get("url") or "")):
                return parse_offer(url, item)
        return await super().extract(url, html, fetch) if html.ok else None


ADAPTER = OlxAdapter()
