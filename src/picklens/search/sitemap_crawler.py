import argparse
import asyncio
import base64
import gzip
import re
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urlsplit

from lxml import etree
from sqlalchemy.dialects.postgresql import insert

from picklens.config import get_settings
from picklens.db.models import UrlIndexEntry
from picklens.db.session import Database
from picklens.domain import FetchRequest
from picklens.fetch.base import FetchClient
from picklens.fetch.factory import build_fetch_client
from picklens.identity.normalizer import compact
from picklens.observability import configure_logging, get_logger
from picklens.redis_client import connect
from picklens.registry import DomainConfig, DomainRegistry, domain_of, get_domain_registry

log = get_logger(__name__)
BATCH_SIZE = 1000
MAX_SITEMAP_FILES = 400
_PARSER = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True)


@dataclass
class SitemapUrl:
    url: str
    lastmod: datetime | None = None


@dataclass
class FeedOffer:
    url: str
    title: str
    model_token: str
    payload: dict[str, Any] = field(default_factory=dict)


def _decode(body: str) -> bytes:
    raw = base64.b64decode(body)
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _local(tag: object) -> str:
    return tag.split("}", 1)[-1] if isinstance(tag, str) else ""


def parse_sitemap(xml: bytes) -> tuple[list[str], list[SitemapUrl]]:
    if not xml.strip():
        return [], []
    root = etree.fromstring(xml, _PARSER)
    if root is None:
        return [], []
    children: list[str] = []
    urls: list[SitemapUrl] = []
    kind = _local(root.tag)
    for node in root:
        values = {_local(child.tag): (child.text or "").strip() for child in node}
        loc = values.get("loc")
        if not loc:
            continue
        if kind == "sitemapindex":
            children.append(loc)
        else:
            urls.append(SitemapUrl(loc, _parse_date(values.get("lastmod"))))
    return children, urls


def parse_yml_feed(xml: bytes) -> list[FeedOffer]:
    if not xml.strip():
        return []
    root = etree.fromstring(xml, _PARSER)
    if root is None:
        return []
    offers: list[FeedOffer] = []
    for offer in root.iter("offer"):
        fields: dict[str, Any] = {_local(child.tag): (child.text or "").strip() for child in offer}
        barcodes = [(child.text or "").strip() for child in offer if _local(child.tag) == "barcode"]
        params = {
            child.get("name", ""): (child.text or "").strip()
            for child in offer
            if _local(child.tag) == "param"
        }
        url = fields.get("url")
        if not url:
            continue
        title = fields.get("name") or " ".join(
            filter(None, [fields.get("typePrefix"), fields.get("vendor"), fields.get("model")])
        )
        token_source = " ".join(
            filter(None, [fields.get("vendor"), fields.get("model"), fields.get("vendorCode"), title])
        )
        offers.append(
            FeedOffer(
                url=url,
                title=title,
                model_token=compact(token_source),
                payload={
                    "id": offer.get("id"),
                    "available": offer.get("available"),
                    "price": fields.get("price"),
                    "currency": fields.get("currencyId") or "UAH",
                    "vendor": fields.get("vendor"),
                    "model": fields.get("model"),
                    "vendor_code": fields.get("vendorCode"),
                    "name": title,
                    "barcodes": barcodes,
                    "params": params,
                    "description": fields.get("description"),
                },
            )
        )
    return offers


def slug_of(url: str) -> str:
    path = unquote(urlsplit(url).path)
    return path.strip("/")


def url_model_token(url: str) -> str:
    return compact(re.sub(r"[/_]+", " ", slug_of(url)))


class SitemapCrawler:
    def __init__(self, db: Database, fetch: FetchClient, registry: DomainRegistry) -> None:
        self._db = db
        self._fetch = fetch
        self._registry = registry

    async def _get(self, url: str) -> bytes | None:
        result = await self._fetch.fetch(FetchRequest(url=url, binary=True, max_level=1, crawl=True))
        if not result.ok:
            log.warning("sitemap_fetch_failed", url=url, status=result.status, error=result.error)
            return None
        return _decode(result.body)

    async def iter_sitemap_urls(self, config: DomainConfig) -> AsyncIterator[SitemapUrl]:
        queue = list(config.sitemaps)
        seen: set[str] = set()
        filters = [re.compile(p) for p in config.sitemap_url_filters]
        while queue and len(seen) < MAX_SITEMAP_FILES:
            sitemap = queue.pop(0)
            if sitemap in seen:
                continue
            seen.add(sitemap)
            body = await self._get(sitemap)
            if body is None:
                continue
            children, urls = parse_sitemap(body)
            if not children and not urls:
                log.warning("sitemap_empty", url=sitemap, bytes=len(body))
            queue.extend(c for c in children if not filters or any(f.search(c) for f in filters))
            for item in urls:
                yield item

    def is_product_url(self, config: DomainConfig, url: str) -> bool:
        if config.path_prefix and not urlsplit(url).path.startswith(config.path_prefix):
            return False
        if not config.product_url_patterns:
            return True
        return any(re.search(p, url) for p in config.product_url_patterns)

    async def crawl_domain(self, config: DomainConfig) -> int:
        stored = 0
        batch: list[dict[str, Any]] = []
        async for item in self.iter_sitemap_urls(config):
            if domain_of(item.url) != config.domain or not self.is_product_url(config, item.url):
                continue
            batch.append(
                {
                    "url": item.url,
                    "domain": config.domain,
                    "slug": slug_of(item.url),
                    "model_token": url_model_token(item.url),
                    "lastmod": item.lastmod,
                    "source": "sitemap",
                }
            )
            if len(batch) >= BATCH_SIZE:
                stored += await self._upsert(batch)
                batch = []
            if stored + len(batch) >= config.sitemap_max_urls:
                break
        if batch:
            stored += await self._upsert(batch)
        stored += await self.crawl_feeds(config)
        log.info("sitemap_domain_done", domain=config.domain, urls=stored)
        return stored

    async def crawl_feeds(self, config: DomainConfig) -> int:
        stored = 0
        for feed_url in config.feeds:
            body = await self._get(feed_url)
            if body is None:
                continue
            rows = [
                {
                    "url": offer.url,
                    "domain": config.domain,
                    "slug": slug_of(offer.url),
                    "title": offer.title,
                    "model_token": offer.model_token + url_model_token(offer.url),
                    "source": "feed",
                    "payload": offer.payload,
                    "lastmod": datetime.now(UTC),
                }
                for offer in parse_yml_feed(body)
            ]
            for start in range(0, len(rows), BATCH_SIZE):
                stored += await self._upsert(rows[start : start + BATCH_SIZE])
        return stored

    async def _upsert(self, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        deduped = list({row["url"]: row for row in rows}.values())
        statement = insert(UrlIndexEntry).values(deduped)
        statement = statement.on_conflict_do_update(
            index_elements=[UrlIndexEntry.url],
            set_={
                "title": statement.excluded.title,
                "slug": statement.excluded.slug,
                "model_token": statement.excluded.model_token,
                "lastmod": statement.excluded.lastmod,
                "source": statement.excluded.source,
                "payload": statement.excluded.payload,
                "seen_at": datetime.now(UTC),
            },
        )
        async with self._db.session() as session:
            await session.execute(statement)
        return len(deduped)

    async def crawl(self, domains: Iterable[str] | None = None) -> dict[str, int]:
        wanted = set(domains or [])
        results: dict[str, int] = {}
        for config in self._registry.all():
            if (wanted and config.domain not in wanted) or not (config.sitemaps or config.feeds):
                continue
            try:
                results[config.domain] = await self.crawl_domain(config)
            except Exception:
                log.exception("sitemap_domain_failed", domain=config.domain)
                results[config.domain] = -1
        return results


async def main(domains: list[str], every_days: float | None) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    db = Database(settings.database_url)
    redis = connect(settings.redis_url)
    fetch = build_fetch_client(settings, redis, get_domain_registry())
    crawler = SitemapCrawler(db, fetch, get_domain_registry())
    try:
        while True:
            results = await crawler.crawl(domains)
            log.info("sitemap_crawl_done", results=results)
            if not every_days:
                break
            await asyncio.sleep(every_days * 86400)
    finally:
        await fetch.close()
        await redis.aclose()
        await db.dispose()


def run() -> None:
    parser = argparse.ArgumentParser(description="Crawl sitemaps and YML feeds into the URL index")
    parser.add_argument("domains", nargs="*")
    parser.add_argument("--every-days", type=float, default=None)
    args = parser.parse_args()
    asyncio.run(main(args.domains, args.every_days))
