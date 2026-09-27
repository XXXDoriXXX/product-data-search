from redis.asyncio import Redis

from pds.config import Settings
from pds.fetch.base import FetchClient, LevelFetcher
from pds.fetch.cascade import CascadeFetchClient
from pds.fetch.levels import (
    CamoufoxFetcher,
    CurlCffiFetcher,
    HttpxFetcher,
    PatchrightFetcher,
    UnblockerFetcher,
)
from pds.fetch.proxy import build_proxy_provider
from pds.fetch.queue import QueueFetchClient
from pds.fetch.robots import RobotsPolicy
from pds.fetch.state import CookieStore, FetchMetrics, RedisRateLimiter
from pds.registry import DomainRegistry


def build_level_fetchers(settings: Settings) -> dict[int, LevelFetcher]:
    fetchers: dict[int, LevelFetcher] = {0: HttpxFetcher(), 1: CurlCffiFetcher()}
    if settings.browser_enabled:
        fetchers[2] = PatchrightFetcher()
        fetchers[3] = CamoufoxFetcher()
    if settings.unblocker_url:
        fetchers[4] = UnblockerFetcher(
            settings.unblocker_url, settings.unblocker_api_key, settings.unblocker_cost_per_request_usd
        )
    return fetchers


def build_cascade(settings: Settings, redis: Redis, registry: DomainRegistry) -> CascadeFetchClient:
    return CascadeFetchClient(
        settings=settings,
        registry=registry,
        fetchers=build_level_fetchers(settings),
        proxy=build_proxy_provider(settings),
        limiter=RedisRateLimiter(redis),
        cookies=CookieStore(redis),
        metrics=FetchMetrics(redis),
        robots=RobotsPolicy(redis, CurlCffiFetcher()) if settings.respect_robots else None,
    )


def build_fetch_client(settings: Settings, redis: Redis, registry: DomainRegistry) -> FetchClient:
    if settings.fetch_mode == "queue":
        return QueueFetchClient(redis, timeout_s=settings.fetch_timeout_s * 4 + 60)
    return build_cascade(settings, redis, registry)
