import re
from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import urlencode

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
from pds.extract.structured import parse_html, product_listings
from pds.extract.values import image_address, parse_price
from pds.fetch.base import FetchClient
from pds.identity.normalizer import ModelId
from pds.sites.base import SiteAdapter, load_json

API_PARAMS = {"front-type": "xl", "country": "UA", "lang": "ua"}
SEARCH_API = "https://search.rozetka.com.ua/ua/search/api/v6/"
MAIN_API = "https://product-api.rozetka.com.ua/v4/goods/get-main"
DETAILS_API = "https://common-api.rozetka.com.ua/v1/api/product/details"
CHARACTERISTIC_API = "https://product-api.rozetka.com.ua/v4/goods/get-characteristic"
COMMENTS_API = "https://product-api.rozetka.com.ua/v4/comments/get"
GOODS_ID_RE = re.compile(r"/p(\d{5,})/?")
MAX_SEARCH_HITS = 20
SELL_STATUS = {
    "available": Availability.IN_STOCK,
    "limited": Availability.IN_STOCK,
    "waiting_for_supply": Availability.ON_ORDER,
    "call_back": Availability.ON_ORDER,
    "out_of_stock": Availability.OUT_OF_STOCK,
    "unavailable": Availability.OUT_OF_STOCK,
    "archive": Availability.OUT_OF_STOCK,
}
ROZETKA_SELLER_ID = 5
JSON_HEADERS = {"Accept": "application/json, text/plain, */*"}


def api_url(base: str, **params: object) -> str:
    return f"{base}?{urlencode({**API_PARAMS, **{k: str(v) for k, v in params.items()}})}"


def goods_id(url: str) -> str | None:
    match = GOODS_ID_RE.search(url)
    return match.group(1) if match else None


def product_page(item: dict[str, Any]) -> str:
    href = str(item["href"])
    return href if goods_id(href) else f"https://rozetka.com.ua/ua/{item['id']}/p{item['id']}/"


def _data(result: FetchResult) -> Any:
    if not result.ok:
        return None
    payload = load_json(result.body)
    return payload.get("data") if isinstance(payload, dict) else None


def parse_characteristics(groups: list[dict[str, Any]]) -> list[SpecItem]:
    specs: list[SpecItem] = []
    for group in groups:
        for option in group.get("options") or []:
            values = [v.get("title") for v in option.get("values") or [] if v.get("title")]
            title = option.get("title")
            if not title or not values:
                continue
            value = ", ".join(str(v) for v in values)
            specs.append(
                SpecItem(
                    label=str(title),
                    value=value,
                    group=group.get("groupTitle") or None,
                    snippet=f"{title}: {value}"[:300],
                )
            )
    return specs


def parse_comments(data: dict[str, Any]) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for comment in data.get("comments") or []:
        parts = [str(comment.get("text") or "").strip()]
        if comment.get("dignity"):
            parts.append(f"Переваги: {str(comment['dignity']).strip()}")
        if comment.get("shortcomings"):
            parts.append(f"Недоліки: {str(comment['shortcomings']).strip()}")
        text = "\n".join(p for p in parts if p)
        if not text:
            continue
        mark = comment.get("mark")
        created = comment.get("created") or {}
        published = None
        if created.get("year") and created.get("month") and created.get("day"):
            published = datetime(int(created["year"]), int(created["month"]), int(created["day"]), tzinfo=UTC)
        reviews.append(
            ReviewData(
                text=text, rating=float(mark) if mark else None, best_rating=5.0, published_at=published
            )
        )
    return reviews


def _description(value: object) -> str | None:
    if not isinstance(value, dict) or not value.get("text"):
        return None
    return " ".join(re.sub(r"<[^>]+>", " ", str(value["text"])).split())[:2000]


def parse_main(url: str, main: dict[str, Any]) -> ExtractedRecord:
    breadcrumbs = [str(b.get("title")) for b in main.get("breadcrumbs") or [] if b.get("title")]
    price = parse_price(main.get("price"))
    seller = "Rozetka" if main.get("seller_id") == ROZETKA_SELLER_ID else "Продавець на Rozetka"
    status = str(main.get("sell_status") or "")
    offer = OfferData(
        price=price,
        currency="UAH",
        availability=SELL_STATUS.get(status, Availability.UNKNOWN),
        shop=seller,
        condition="used" if main.get("state") not in (None, "new") else "new",
        url=main.get("href") or url,
        snippet=f"price={main.get('price')}; sell_status={status}; seller_id={main.get('seller_id')}",
    )
    title = str(main.get("title") or "")
    return ExtractedRecord(
        url=url,
        domain="rozetka.com.ua",
        extractor="adapter:rozetka:api",
        title=title,
        brand=main.get("brand") or main.get("brand_name"),
        breadcrumbs=breadcrumbs,
        offers=[offer] if price is not None else [],
        rating_value=float(main["comments_mark"])
        if main.get("comments_mark") not in (None, "", "0", 0)
        else None,
        rating_count=int(main["comments_amount"]) if main.get("comments_amount") else None,
        description=_description(main.get("description")),
        page_text=" ".join([title, *breadcrumbs]),
    )


class RozetkaAdapter(SiteAdapter):
    domain = "rozetka.com.ua"
    searchable_for: ClassVar[frozenset[Intent]] = frozenset(
        {Intent.SPECS, Intent.OFFERS, Intent.REVIEWS, Intent.ALL}
    )
    supports_keywords: ClassVar[bool] = True

    def is_product_url(self, url: str) -> bool:
        return goods_id(url) is not None

    def product_request(self, url: str) -> FetchRequest:
        gid = goods_id(url)
        if gid is None:
            return FetchRequest(url=url)
        return FetchRequest(url=api_url(MAIN_API, goodsId=gid), headers=JSON_HEADERS, max_level=1)

    async def search(self, model: ModelId, intent: Intent, fetch: FetchClient) -> list[SearchHit]:
        found = _data(
            await fetch.fetch(
                FetchRequest(url=api_url(SEARCH_API, text=model.core), headers=JSON_HEADERS, max_level=1)
            )
        )
        ids = [g["id"] for g in (found or {}).get("goods") or [] if g.get("id")][:MAX_SEARCH_HITS]
        return [
            self.hit(
                url=await self._own_page(item, fetch),
                title=str(item["title"]),
                rank=rank,
                price=item.get("price"),
            )
            for rank, item in enumerate(await self._details(ids, fetch), start=1)
            if self.mentions(model, item["title"])
        ]

    async def _own_page(self, item: dict[str, Any], fetch: FetchClient) -> str:
        if goods_id(str(item["href"])):
            return str(item["href"])
        url = api_url(MAIN_API, goodsId=item["id"])
        main = _data(await fetch.fetch(FetchRequest(url=url, headers=JSON_HEADERS, max_level=1)))
        return str((main or {}).get("href") or product_page(item))

    async def _details(self, ids: list[Any], fetch: FetchClient) -> list[dict[str, Any]]:
        if not ids:
            return []
        url = api_url(DETAILS_API, ids=",".join(str(gid) for gid in ids))
        items = _data(await fetch.fetch(FetchRequest(url=url, headers=JSON_HEADERS, max_level=1)))
        order = {str(gid): position for position, gid in enumerate(ids)}
        named = [
            {**item, "title": item.get("title_original") or item["title"]}
            for item in items or []
            if item.get("title") and item.get("href")
        ]
        return sorted(named, key=lambda item: order.get(str(item.get("id")), len(order)))

    async def _listings(self, ids: list[Any], fetch: FetchClient) -> list[Listing]:
        listings: list[Listing] = []
        for item in await self._details(ids, fetch):
            page_url = product_page(item)
            record = parse_main(page_url, item)
            offer = record.offers[0] if record.offers else None
            listings.append(
                Listing(
                    title=str(item["title"]),
                    url=page_url,
                    domain=self.domain,
                    shop=offer.shop if offer and offer.shop else "Rozetka",
                    price=offer.price if offer else None,
                    rating=record.rating_value,
                    rating_count=record.rating_count,
                    availability=offer.availability if offer else Availability.UNKNOWN,
                    condition=offer.condition if offer else "new",
                    details=str(item.get("docket") or ""),
                    image_url=image_address((item.get("images") or {}).get("main")),
                )
            )
        return listings

    async def _category_listings(self, url: str, fetch: FetchClient, limit: int) -> list[Listing]:
        page = await fetch.fetch(FetchRequest(url=url, max_level=1))
        tree = parse_html(page.body) if page.ok else None
        if tree is None:
            return []
        listings = []
        for item in product_listings(tree, url)[:limit]:
            listings.append(
                Listing(
                    title=item.name,
                    url=item.url,
                    domain=self.domain,
                    shop="Rozetka",
                    price=item.offer.price if item.offer else None,
                    rating=item.rating,
                    rating_count=item.rating_count,
                    availability=item.offer.availability if item.offer else Availability.UNKNOWN,
                    details=item.brand,
                    image_url=item.image_url,
                )
            )
        if not listings:
            ids = list(dict.fromkeys(GOODS_ID_RE.findall(page.body)))
            return await self._listings(ids[:limit], fetch)
        return listings

    async def keyword_search(self, text: str, fetch: FetchClient, limit: int) -> list[Listing]:
        found = _data(
            await fetch.fetch(
                FetchRequest(url=api_url(SEARCH_API, text=text), headers=JSON_HEADERS, max_level=1)
            )
        )
        navigate = ((found or {}).get("meta") or {}).get("navigateTo") or {}
        if not (found or {}).get("goods") and navigate.get("path"):
            return await self._category_listings(f"https://rozetka.com.ua{navigate['path']}", fetch, limit)
        ids = [g["id"] for g in (found or {}).get("goods") or [] if g.get("id")]
        return await self._listings(ids[:limit], fetch)

    async def extract(self, url: str, page: FetchResult, fetch: FetchClient) -> ExtractedRecord | None:
        gid = goods_id(url)
        main = _data(page)
        if gid is None or not isinstance(main, dict):
            return await super().extract(url, page, fetch)
        record = parse_main(url, main)
        characteristics = _data(
            await fetch.fetch(
                FetchRequest(url=api_url(CHARACTERISTIC_API, goodsId=gid), headers=JSON_HEADERS, max_level=1)
            )
        )
        if isinstance(characteristics, list):
            record.specs = parse_characteristics(characteristics)
        comments = _data(
            await fetch.fetch(
                FetchRequest(
                    url=api_url(COMMENTS_API, goods=gid, page=1, sort="date", limit=10),
                    headers=JSON_HEADERS,
                    max_level=1,
                )
            )
        )
        if isinstance(comments, dict):
            record.reviews = parse_comments(comments)
        record.page_text = " ".join([record.page_text, *(f"{s.label}: {s.value}" for s in record.specs)])
        return record


ADAPTER = RozetkaAdapter()
