from datetime import UTC, datetime

import fakeredis
import pytest
from tests.unit.test_robots import RobotsFetcher

from picklens.config import Settings
from picklens.domain import FetchRequest, FetchResult
from picklens.fetch.base import HarvestedCookies, ProxySession
from picklens.fetch.blocking import detect_block
from picklens.fetch.cascade import CascadeFetchClient
from picklens.fetch.proxy import DirectProxy, RotatingResidentialProxy, StaticProxyPool
from picklens.fetch.robots import RobotsPolicy
from picklens.fetch.state import CookieStore, FetchMetrics, RedisRateLimiter
from picklens.registry import DomainConfig, DomainRegistry

GOOD_HTML = "<html><head><title>ok</title></head><body>" + "x" * 2000 + "</body></html>"
CHALLENGE_HTML = "<html><head><title>Just a moment...</title></head><body>cf_chl_opt</body></html>"


class ScriptedFetcher:
    def __init__(self, level: int, responses: list[tuple[int, str]], harvest: bool = False) -> None:
        self.level = level
        self.name = f"scripted-{level}"
        self._responses = responses
        self._harvest = harvest
        self.calls: list[HarvestedCookies | None] = []

    async def fetch(
        self, request: FetchRequest, proxy: ProxySession, cookies: HarvestedCookies | None, timeout_s: float
    ) -> tuple[FetchResult, HarvestedCookies | None]:
        self.calls.append(cookies)
        status, body = self._responses[min(len(self.calls) - 1, len(self._responses) - 1)]
        block = detect_block(status, body, "text/html")
        result = FetchResult(
            url=request.url,
            final_url=request.url,
            status=status,
            body=body,
            content_type="text/html",
            level=self.level,
            fetched_at=datetime.now(UTC),
            blocked=block is not None,
            block_reason=block,
        )
        harvested = (
            HarvestedCookies({"cf_clearance": "abc"}, "UA/1.0", proxy.session_id) if self._harvest else None
        )
        return result, harvested


def make_client(
    redis: fakeredis.FakeAsyncRedis,
    fetchers: dict[int, ScriptedFetcher],
    start_level: int = 1,
    robots: RobotsPolicy | None = None,
    block_retries: int = 0,
) -> CascadeFetchClient:
    registry = DomainRegistry(
        [
            DomainConfig(
                domain="shop.ua",
                source_type="top_retailer",
                start_level=start_level,
                rps=1000,
                burst=100,
                block_retries=block_retries,
                block_retry_delay_s=0.01,
            )
        ]
    )
    return CascadeFetchClient(
        settings=Settings(fetch_max_level=3),
        registry=registry,
        fetchers=fetchers,
        proxy=DirectProxy(),
        limiter=RedisRateLimiter(redis),
        cookies=CookieStore(redis),
        metrics=FetchMetrics(redis),
        robots=robots,
    )


@pytest.mark.parametrize(
    ("status", "body", "blocked"),
    [
        (200, GOOD_HTML, False),
        (200, CHALLENGE_HTML, True),
        (403, GOOD_HTML, True),
        (429, "", True),
        (404, GOOD_HTML, False),
        (200, "<html><body>tiny</body></html>", True),
        (200, GOOD_HTML + '<div class="g-recaptcha"></div>' + "y" * 50000, False),
        (200, '<html><body><div class="g-recaptcha"></div>' + "y" * 1000 + "</body></html>", True),
        (200, '{"items": []}', False),
    ],
)
def test_detect_block(status: int, body: str, blocked: bool) -> None:
    assert (detect_block(status, body, "") is not None) == blocked


async def test_cascade_escalates_until_success_and_harvests_cookies(redis: fakeredis.FakeAsyncRedis) -> None:
    l1 = ScriptedFetcher(1, [(403, CHALLENGE_HTML)])
    l2 = ScriptedFetcher(2, [(200, GOOD_HTML)], harvest=True)
    client = make_client(redis, {1: l1, 2: l2})
    result = await client.fetch(FetchRequest(url="https://shop.ua/p/1"))
    assert result.ok
    assert result.level == 2
    assert [a["outcome"] for a in result.attempts] == ["blocked", "ok"]
    stored = await CookieStore(redis).load("shop.ua", "direct")
    assert stored is not None
    assert stored.cookies == {"cf_clearance": "abc"}


async def test_cascade_reuses_harvested_cookies_at_curl_level(redis: fakeredis.FakeAsyncRedis) -> None:
    await CookieStore(redis).save("shop.ua", HarvestedCookies({"cf_clearance": "abc"}, "UA/1.0", "direct"))
    await FetchMetrics(redis).remember_level("shop.ua", 2)
    l1 = ScriptedFetcher(1, [(200, GOOD_HTML)])
    l2 = ScriptedFetcher(2, [(200, GOOD_HTML)])
    client = make_client(redis, {1: l1, 2: l2})
    result = await client.fetch(FetchRequest(url="https://shop.ua/p/2"))
    assert result.ok
    assert result.level == 1
    assert l1.calls[0] is not None
    assert l2.calls == []


async def test_cascade_drops_stale_cookies_and_falls_back_to_browser(redis: fakeredis.FakeAsyncRedis) -> None:
    await CookieStore(redis).save("shop.ua", HarvestedCookies({"cf_clearance": "old"}, "UA/1.0", "direct"))
    await FetchMetrics(redis).remember_level("shop.ua", 2)
    l1 = ScriptedFetcher(1, [(403, CHALLENGE_HTML)])
    l2 = ScriptedFetcher(2, [(200, GOOD_HTML)], harvest=True)
    client = make_client(redis, {1: l1, 2: l2})
    result = await client.fetch(FetchRequest(url="https://shop.ua/p/3"))
    assert result.level == 2
    stored = await CookieStore(redis).load("shop.ua", "direct")
    assert stored is not None
    assert stored.cookies == {"cf_clearance": "abc"}


async def test_cascade_does_not_escalate_on_not_found(redis: fakeredis.FakeAsyncRedis) -> None:
    l1 = ScriptedFetcher(1, [(404, GOOD_HTML)])
    l2 = ScriptedFetcher(2, [(200, GOOD_HTML)])
    client = make_client(redis, {1: l1, 2: l2})
    result = await client.fetch(FetchRequest(url="https://shop.ua/missing"))
    assert result.status == 404
    assert l2.calls == []


async def test_cascade_respects_disabled_escalation(redis: fakeredis.FakeAsyncRedis) -> None:
    l0 = ScriptedFetcher(0, [(403, CHALLENGE_HTML)])
    l1 = ScriptedFetcher(1, [(200, GOOD_HTML)])
    client = make_client(redis, {0: l0, 1: l1})
    result = await client.fetch(FetchRequest(url="https://shop.ua/x", min_level=0, allow_escalation=False))
    assert result.blocked
    assert l1.calls == []


async def test_cascade_records_metrics_per_domain_and_level(redis: fakeredis.FakeAsyncRedis) -> None:
    l1 = ScriptedFetcher(1, [(403, CHALLENGE_HTML)])
    l2 = ScriptedFetcher(2, [(200, GOOD_HTML)])
    client = make_client(redis, {1: l1, 2: l2})
    await client.fetch(FetchRequest(url="https://shop.ua/p/4"))
    snapshot = await FetchMetrics(redis).snapshot()
    assert snapshot["shop.ua"]["L1"]["blocked"] == 1
    assert snapshot["shop.ua"]["L2"]["ok"] == 1
    assert await FetchMetrics(redis).remembered_level("shop.ua") == 2


async def test_rate_limiter_spaces_requests(redis: fakeredis.FakeAsyncRedis) -> None:
    limiter = RedisRateLimiter(redis)
    assert await limiter.reserve("d", rate_per_s=1, burst=1) == 0
    wait = await limiter.reserve("d", rate_per_s=1, burst=1)
    assert 0.5 < wait <= 1.0


async def test_rate_limiter_times_out_when_wait_is_too_long(redis: fakeredis.FakeAsyncRedis) -> None:
    limiter = RedisRateLimiter(redis)
    await limiter.acquire("slow", rate_per_s=0.01, burst=1)
    with pytest.raises(TimeoutError):
        await limiter.acquire("slow", rate_per_s=0.01, burst=1, max_wait_s=1)


def test_static_proxy_pool_rotates_away_from_bad_proxy() -> None:
    pool = StaticProxyPool(["http://p1:1", "http://p2:2"])
    first = pool.session_for("shop.ua")
    assert pool.session_for("shop.ua") == first
    pool.mark_bad(first)
    second = pool.session_for("shop.ua")
    assert second != first


def test_rotating_proxy_keeps_sticky_session_until_marked_bad() -> None:
    proxy = RotatingResidentialProxy("http://user-session-{session}:pw@gw:7000")
    first = proxy.session_for("shop.ua")
    assert proxy.session_for("shop.ua") == first
    assert first.url is not None
    assert first.session_id.removeprefix("rot-") in first.url
    proxy.mark_bad(first)
    assert proxy.session_for("shop.ua") != first


async def test_cascade_refuses_urls_disallowed_by_robots(redis: fakeredis.FakeAsyncRedis) -> None:

    from picklens.fetch.robots import RobotsPolicy

    l1 = ScriptedFetcher(1, [(200, GOOD_HTML)])
    client = make_client(redis, {1: l1})
    client._robots = RobotsPolicy(redis, RobotsFetcher(200, "User-agent: *\nDisallow: /api/\n"))
    blocked = await client.fetch(FetchRequest(url="https://shop.ua/api/search?q=x", crawl=True))
    allowed = await client.fetch(FetchRequest(url="https://shop.ua/p/1", crawl=True))
    on_demand = await client.fetch(FetchRequest(url="https://shop.ua/api/search?q=x"))
    assert blocked.error == "robots_disallowed"
    assert allowed.ok
    assert on_demand.ok
    assert len(l1.calls) == 2


def test_detect_block_flags_prom_ssr_skipped_shell() -> None:
    shell = (
        "<html><head><script>window._SSR_SKIPPED=true;</script></head><body>" + "x" * 8000 + "</body></html>"
    )
    assert detect_block(200, shell, "text/html") is not None


async def test_domain_blocked_on_every_level_cools_down(redis: fakeredis.FakeAsyncRedis) -> None:
    l1 = ScriptedFetcher(1, [(403, CHALLENGE_HTML)])
    l2 = ScriptedFetcher(2, [(403, CHALLENGE_HTML)])
    client = make_client(redis, {1: l1, 2: l2})
    first = await client.fetch(FetchRequest(url="https://shop.ua/a"))
    second = await client.fetch(FetchRequest(url="https://shop.ua/b"))
    assert first.blocked
    assert second.error == "domain_blocked_cooldown"
    assert len(l1.calls) == 1
    assert len(l2.calls) == 1


async def test_single_level_block_does_not_cool_down(redis: fakeredis.FakeAsyncRedis) -> None:
    l1 = ScriptedFetcher(1, [(403, CHALLENGE_HTML), (200, GOOD_HTML)])
    client = make_client(redis, {1: l1})
    await client.fetch(FetchRequest(url="https://shop.ua/a"))
    second = await client.fetch(FetchRequest(url="https://shop.ua/b"))
    assert second.ok


async def test_challenge_is_retried_on_the_same_level_when_the_domain_allows_it(
    redis: fakeredis.FakeAsyncRedis,
) -> None:
    l1 = ScriptedFetcher(1, [(403, CHALLENGE_HTML), (403, CHALLENGE_HTML), (200, GOOD_HTML)])
    client = make_client(redis, {1: l1}, block_retries=2)
    result = await client.fetch(FetchRequest(url="https://shop.ua/a"))
    assert result.ok
    assert len(l1.calls) == 3
    assert [a["outcome"] for a in result.attempts] == ["blocked", "blocked", "ok"]
    assert not await FetchMetrics(redis).is_blocked("shop.ua")


async def test_block_retries_stop_after_the_configured_count(redis: fakeredis.FakeAsyncRedis) -> None:
    l1 = ScriptedFetcher(1, [(403, CHALLENGE_HTML)])
    client = make_client(redis, {1: l1}, block_retries=1)
    result = await client.fetch(FetchRequest(url="https://shop.ua/a"))
    assert result.blocked
    assert len(l1.calls) == 2


async def test_not_found_is_not_retried(redis: fakeredis.FakeAsyncRedis) -> None:
    l1 = ScriptedFetcher(1, [(404, GOOD_HTML)])
    client = make_client(redis, {1: l1}, block_retries=2)
    await client.fetch(FetchRequest(url="https://shop.ua/a"))
    assert len(l1.calls) == 1


async def test_background_crawl_does_not_consume_the_interactive_rate_budget(
    redis: fakeredis.FakeAsyncRedis,
) -> None:
    l1 = ScriptedFetcher(1, [(200, GOOD_HTML)])
    registry = DomainRegistry(
        [DomainConfig(domain="shop.ua", source_type="top_retailer", start_level=1, rps=0.01, burst=1)]
    )
    client = CascadeFetchClient(
        settings=Settings(fetch_max_level=3),
        registry=registry,
        fetchers={1: l1},
        proxy=DirectProxy(),
        limiter=RedisRateLimiter(redis),
        cookies=CookieStore(redis),
        metrics=FetchMetrics(redis),
    )
    crawled = await client.fetch(FetchRequest(url="https://shop.ua/sitemap.xml", crawl=True))
    interactive = await client.fetch(FetchRequest(url="https://shop.ua/p/1"))
    assert crawled.ok
    assert interactive.ok


async def test_crawl_and_interactive_budgets_together_stay_within_the_domain_rate(
    redis: fakeredis.FakeAsyncRedis,
) -> None:
    domain_rps = 2.0
    calls: list[tuple[str, float, int]] = []

    class RecordingLimiter(RedisRateLimiter):
        async def acquire(self, key: str, rate_per_s: float, burst: int, max_wait_s: float = 60) -> float:
            calls.append((key, rate_per_s, burst))
            return 0.0

    registry = DomainRegistry(
        [DomainConfig(domain="shop.ua", source_type="top_retailer", start_level=1, rps=domain_rps, burst=2)]
    )
    client = CascadeFetchClient(
        settings=Settings(fetch_max_level=3),
        registry=registry,
        fetchers={1: ScriptedFetcher(1, [(200, GOOD_HTML)])},
        proxy=DirectProxy(),
        limiter=RecordingLimiter(redis),
        cookies=CookieStore(redis),
        metrics=FetchMetrics(redis),
    )
    await client.fetch(FetchRequest(url="https://shop.ua/sitemap.xml", crawl=True))
    await client.fetch(FetchRequest(url="https://shop.ua/p/1"))
    rates = {key: rate for key, rate, _ in calls}
    assert set(rates) == {"crawl:shop.ua", "shop.ua"}
    assert sum(rates.values()) <= domain_rps + 1e-9
