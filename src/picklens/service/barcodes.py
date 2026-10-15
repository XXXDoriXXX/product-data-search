import asyncio
from collections import Counter
from typing import Protocol

import httpx
from pydantic import BaseModel

from picklens.fetch.guard import UnsafeUrl
from picklens.identity.gtin import normalize_gtins
from picklens.observability import get_logger
from picklens.query.parser import parse_query
from picklens.registry import domain_of
from picklens.search.base import ProviderUnavailable, SearchProvider
from picklens.search.discovery import SKIPPED_EXTENSIONS, SKIPPED_HOSTS
from picklens.search.urls import canonical_url
from picklens.service.pages import PageContent, PageRequest, PageService

log = get_logger(__name__)

MAX_PAGES = 8
HITS_PER_QUERY = 10
PAGE_CHARS = 2000
PER_PAGE_TIMEOUT_S = 45


class GtinCatalog(Protocol):
    async def model_for_gtin(self, gtin: str) -> tuple[str | None, str] | None: ...


class BarcodeMatch(BaseModel):
    gtin: str
    brand: str | None
    model: str
    source: str
    pages: int = 0


def model_on_page(page: PageContent) -> tuple[str | None, str] | None:
    parsed = parse_query(page.title or "")
    brand = page.brand or parsed.brand
    if parsed.model is not None:
        return brand, parsed.model.raw.strip()
    if page.model_codes:
        return brand, page.model_codes[0]
    return None


class BarcodeResolver:
    def __init__(self, catalog: GtinCatalog, providers: list[SearchProvider], pages: PageService) -> None:
        self._catalog = catalog
        self._providers = providers
        self._pages = pages

    async def _urls(self, raw: str) -> list[str]:
        urls: list[str] = []
        for provider in self._providers:
            if provider.cost_per_query_usd or not getattr(provider, "available", True):
                continue
            for query in (f'"{raw}"', raw):
                try:
                    hits = await provider.search(query, limit=HITS_PER_QUERY)
                except (ProviderUnavailable, httpx.HTTPError, ValueError) as exc:
                    log.info("barcode_search_failed", provider=provider.name, error=str(exc))
                    continue
                for hit in hits:
                    url = canonical_url(hit.url)
                    host = domain_of(url)
                    if host and not SKIPPED_HOSTS.search(host) and not SKIPPED_EXTENSIONS.search(url):
                        urls.append(url)
            if urls:
                break
        return list(dict.fromkeys(urls))[:MAX_PAGES]

    async def _page(self, url: str) -> PageContent | None:
        try:
            return await asyncio.wait_for(
                self._pages.open(PageRequest(url=url, max_chars=PAGE_CHARS)), PER_PAGE_TIMEOUT_S
            )
        except (UnsafeUrl, TimeoutError):
            return None

    async def resolve(self, raw: str) -> BarcodeMatch | None:
        valid = normalize_gtins([raw])
        if not valid:
            return None
        gtin = next(iter(valid))
        known = await self._catalog.model_for_gtin(gtin)
        if known is not None:
            return BarcodeMatch(gtin=gtin, brand=known[0], model=known[1], source="knowledge_base")
        pages = await asyncio.gather(*(self._page(url) for url in await self._urls(raw.strip())))
        votes: Counter[tuple[str | None, str]] = Counter()
        for page in pages:
            if page is None or not page.ok or gtin not in normalize_gtins(page.gtins):
                continue
            found = model_on_page(page)
            if found is not None:
                votes[found] += 1
        if not votes:
            return None
        (brand, model), count = votes.most_common(1)[0]
        return BarcodeMatch(gtin=gtin, brand=brand, model=model, source="web_pages", pages=count)
