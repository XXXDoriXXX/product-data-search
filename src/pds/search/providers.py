import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from redis.asyncio import Redis
from sqlalchemy import select

from pds.db.models import UrlIndexEntry
from pds.db.session import Database
from pds.domain import FetchRequest, SearchHit
from pds.fetch.base import FetchClient
from pds.fetch.state import RedisRateLimiter
from pds.identity.normalizer import compact
from pds.observability import get_logger
from pds.search.base import UKRAINE, Locale, ProviderUnavailable
from pds.search.urls import is_web_address

log = get_logger(__name__)

SERPER_URL = "https://google.serper.dev/search"
BRIGHTDATA_URL = "https://api.brightdata.com/request"
BING_URL = "https://www.bing.com/search"
BRIGHTDATA_TIMEOUT_S = 60.0
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
CAPTCHA_REASONS = re.compile(r"captcha|suspend|access denied|too many requests|blocked|forbidden", re.I)


class SerperProvider:
    name = "serper"
    cacheable = True

    def __init__(
        self, api_key: str | None, cost_per_query_usd: float, client: httpx.AsyncClient | None = None
    ) -> None:
        self._api_key = api_key
        self.cost_per_query_usd = cost_per_query_usd
        self._client = client or httpx.AsyncClient(timeout=20)

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def search(self, query: str, limit: int = 10, locale: Locale = UKRAINE) -> list[SearchHit]:
        if not self._api_key:
            raise ProviderUnavailable("SERPER_API_KEY is not set")
        response = await self._client.post(
            SERPER_URL,
            headers={"X-API-KEY": self._api_key, "Content-Type": "application/json"},
            json={
                "q": query,
                "gl": locale.country.lower(),
                "hl": locale.language.lower(),
                "num": min(limit, 20),
            },
        )
        if response.status_code in (401, 403):
            raise ProviderUnavailable(f"serper rejected the key: {response.status_code}")
        response.raise_for_status()
        return parse_serper(response.json())[:limit]


def parse_serper(payload: dict[str, Any]) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for item in payload.get("organic", []):
        if item.get("link"):
            hits.append(
                SearchHit(
                    url=item["link"],
                    title=item.get("title", ""),
                    snippet=item.get("snippet", ""),
                    provider="serper",
                    rank=int(item.get("position", len(hits) + 1)),
                )
            )
    for item in payload.get("shopping", []):
        if item.get("link"):
            hits.append(
                SearchHit(
                    url=item["link"],
                    title=item.get("title", ""),
                    snippet=item.get("source", ""),
                    provider="serper",
                    rank=len(hits) + 1,
                    price=_price(item.get("price")),
                )
            )
    return hits


def _price(value: object) -> Decimal | None:
    if value is None:
        return None
    digits = re.sub(r"[^\d,\.]", "", str(value)).replace(",", ".")
    try:
        return Decimal(digits) if digits else None
    except InvalidOperation:
        return None


class BraveProvider:
    name = "brave"
    cacheable = False

    def __init__(
        self, api_key: str | None, cost_per_query_usd: float = 0.0, client: httpx.AsyncClient | None = None
    ) -> None:
        self._api_key = api_key
        self.cost_per_query_usd = cost_per_query_usd
        self._client = client or httpx.AsyncClient(timeout=20)

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def search(self, query: str, limit: int = 10, locale: Locale = UKRAINE) -> list[SearchHit]:
        if not self._api_key:
            raise ProviderUnavailable("BRAVE_API_KEY is not set")
        response = await self._client.get(
            BRAVE_URL,
            params={
                "q": query,
                "country": locale.country.upper(),
                "search_lang": locale.language.lower(),
                "count": min(limit, 20),
            },
            headers={"X-Subscription-Token": self._api_key, "Accept": "application/json"},
        )
        if response.status_code in (401, 403, 422):
            raise ProviderUnavailable(f"brave rejected the request: {response.status_code}")
        response.raise_for_status()
        return parse_brave(response.json())[:limit]


def parse_brave(payload: dict[str, Any]) -> list[SearchHit]:
    results = (payload.get("web") or {}).get("results") or []
    return [
        SearchHit(
            url=item["url"],
            title=item.get("title", ""),
            snippet=re.sub(r"<[^>]+>", "", item.get("description", "")),
            provider="brave",
            rank=i + 1,
        )
        for i, item in enumerate(results)
        if item.get("url")
    ]


class BrightDataProvider:
    name = "brightdata"
    cost_per_query_usd = 0.0

    def __init__(self, api_key: str | None, zone: str, client: httpx.AsyncClient | None = None) -> None:
        self._api_key = api_key
        self._zone = zone
        self._client = client or httpx.AsyncClient(timeout=BRIGHTDATA_TIMEOUT_S)

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def search(self, query: str, limit: int = 10, locale: Locale = UKRAINE) -> list[SearchHit]:
        if not self._api_key:
            raise ProviderUnavailable("BRIGHTDATA_API_KEY is not set")
        country, language = locale.country.lower(), locale.language.lower()
        market = f"{language}-{country.upper()}"
        page = urlencode(
            {"q": query, "cc": country, "setLang": language, "mkt": market, "brd_json": 1}, quote_via=quote
        )
        response = await self._client.post(
            BRIGHTDATA_URL,
            headers={"Authorization": f"Bearer {self._api_key}"},
            json={"zone": self._zone, "url": f"{BING_URL}?{page}", "format": "raw"},
        )
        if response.is_error:
            raise ProviderUnavailable(f"brightdata refused the request: {response.status_code}")
        if not response.text.startswith("{"):
            raise ProviderUnavailable("brightdata could not read the search page")
        hits = parse_brightdata(response.json())[:limit]
        if not hits:
            raise ProviderUnavailable("brightdata returned an empty page")
        return hits


def parse_brightdata(payload: dict[str, Any]) -> list[SearchHit]:
    return [
        SearchHit(
            url=item["link"],
            title=item.get("title") or "",
            snippet=item.get("description") or "",
            provider="brightdata",
            rank=i + 1,
        )
        for i, item in enumerate(payload.get("organic") or [])
        if is_web_address(item.get("link"))
    ]


class SearxngProvider:
    name = "searxng"
    cacheable = True
    cost_per_query_usd = 0.0

    def __init__(
        self,
        base_url: str | None,
        fetch: FetchClient,
        redis: Redis,
        engines: list[str],
        min_interval_s: float = 2.0,
        captcha_cooldown_s: int = 3600,
        lane: str = "searxng",
        burst: int = 1,
        max_wait_s: float = 30,
        engine_timeout_s: float | None = None,
        empty_may_be_failure: bool = False,
    ) -> None:
        self._base_url = base_url.rstrip("/") if base_url else None
        self._fetch = fetch
        self._redis = redis
        self._engines = engines
        self._limiter = RedisRateLimiter(redis, prefix=lane)
        self._lane = lane
        self._burst = burst
        self._max_wait_s = max_wait_s
        self._empty_may_be_failure = empty_may_be_failure
        self._engine_timeout = {"timeout_limit": engine_timeout_s} if engine_timeout_s else {}
        self._min_interval_s = min_interval_s
        self._cooldown_s = captcha_cooldown_s

    @property
    def available(self) -> bool:
        return bool(self._base_url)

    async def active_engines(self) -> list[str]:
        active = []
        for engine in self._engines:
            if not await self._redis.exists(f"{self._lane}:disabled:{engine}"):
                active.append(engine)
        return active

    async def disable_engine(self, engine: str, reason: str) -> None:
        log.warning("searxng_engine_disabled", engine=engine, reason=reason, seconds=self._cooldown_s)
        await self._redis.set(f"{self._lane}:disabled:{engine}", reason, ex=self._cooldown_s)

    async def search(self, query: str, limit: int = 10, locale: Locale = UKRAINE) -> list[SearchHit]:
        if not self._base_url:
            raise ProviderUnavailable("SEARXNG_URL is not set")
        engines = await self.active_engines()
        if not engines:
            raise ProviderUnavailable("all SearXNG engines are cooling down after CAPTCHA")
        await self._limiter.acquire(
            "global", 1 / self._min_interval_s, self._burst, max_wait_s=self._max_wait_s
        )
        params = {
            "q": query,
            "format": "json",
            "language": locale.tag,
            "engines": ",".join(engines),
            **self._engine_timeout,
        }
        result = await self._fetch.fetch(
            FetchRequest(
                url=f"{self._base_url}/search?{urlencode(params)}",
                min_level=0,
                max_level=0,
                allow_escalation=False,
                headers={"Accept": "application/json"},
            )
        )
        if not result.ok:
            raise ProviderUnavailable(f"searxng returned {result.status or result.error}")
        payload = json.loads(result.body)
        silent = payload.get("unresponsive_engines", [])
        for engine, reason in silent:
            if CAPTCHA_REASONS.search(str(reason)):
                await self.disable_engine(engine, str(reason))
        hits = parse_searxng(payload)[:limit]
        if self._empty_may_be_failure and not hits and (silent or len(engines) < len(self._engines)):
            raise ProviderUnavailable("search engines refused to answer")
        return hits


def parse_searxng(payload: dict[str, Any]) -> list[SearchHit]:
    return [
        SearchHit(
            url=item["url"],
            title=item.get("title", ""),
            snippet=item.get("content", "") or "",
            provider="searxng",
            rank=i + 1,
        )
        for i, item in enumerate(payload.get("results", []))
        if item.get("url")
    ]


class UrlIndexProvider:
    name = "url_index"
    cacheable = False
    cost_per_query_usd = 0.0

    def __init__(self, db: Database) -> None:
        self._db = db

    async def search_core(self, core: str, limit: int = 30) -> list[SearchHit]:
        token = compact(core)
        if len(token) < 4:
            return []
        async with self._db.session() as session:
            rows = (
                await session.execute(
                    select(UrlIndexEntry)
                    .where(UrlIndexEntry.model_token.contains(token))
                    .order_by(UrlIndexEntry.lastmod.desc().nulls_last())
                    .limit(limit)
                )
            ).scalars()
            entries = list(rows)
        return [
            SearchHit(
                url=entry.url,
                title=entry.title or entry.slug,
                snippet="",
                provider="feed" if entry.source == "feed" else "url_index",
                rank=i + 1,
                payload=entry.payload,
            )
            for i, entry in enumerate(entries)
        ]

    async def search(self, query: str, limit: int = 30) -> list[SearchHit]:
        return await self.search_core(query, limit)
