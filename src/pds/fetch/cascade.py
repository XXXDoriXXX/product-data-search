import asyncio
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import urlsplit

from pds.config import Settings
from pds.domain import FetchRequest, FetchResult
from pds.fetch.base import MISSING_STATUSES, LevelFetcher, ProxyProvider, ProxySession, ScriptRenderer
from pds.fetch.blocking import needs_javascript, script_check, visible_text
from pds.fetch.robots import RobotsPolicy
from pds.fetch.state import CookieStore, FetchMetrics, RedisRateLimiter
from pds.observability import get_logger
from pds.registry import DomainRegistry, domain_of

log = get_logger(__name__)

BROWSER_LEVEL = 2
BROWSER_LEVELS = frozenset({2, 3})
COOKIE_REUSE_LEVEL = 1
UNBLOCKER_LEVEL = 4
DEFAULT_RPS = 0.5
DEFAULT_BURST = 2
IMAGES_PER_S = 2.0
IMAGES_BURST = 4
BLOCKED_DOMAIN_COOLDOWN_S = 3600
RESCUES_BEFORE_BROWSER_FIRST = 3
GUARDED_LEVEL = 1
CRAWL_RATE_SHARE = 0.3
TOO_MANY_REQUESTS = 429
TOO_FAST_PAUSE_S = 60
MAX_TOO_FAST_PAUSE_S = 3600
TRANSIENT_STATUSES = frozenset({500, 502, 504})
TIMEOUT_ERRORS = frozenset({"Timeout", "ConnectTimeout", "ReadTimeout"})
TRANSIENT_ERRORS = TIMEOUT_ERRORS | {"ConnectionError", "ConnectError", "ReadError", "SSLError", "DNSError"}
TERMINAL_ERRORS = frozenset(
    {
        "DNSError",
        "unsafe_url",
        "too_many_redirects",
        "not_a_text_page",
        "pdf_without_text",
    }
)


class CascadeFetchClient:
    def __init__(
        self,
        settings: Settings,
        registry: DomainRegistry,
        fetchers: Mapping[int, LevelFetcher],
        proxy: ProxyProvider,
        limiter: RedisRateLimiter,
        cookies: CookieStore,
        metrics: FetchMetrics,
        robots: RobotsPolicy | None = None,
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._fetchers = dict(fetchers)
        self._proxy = proxy
        self._limiter = limiter
        self._cookies = cookies
        self._metrics = metrics
        self._robots = robots
        self._browser_slots = asyncio.Semaphore(settings.fetch_concurrency)
        self._http_slots = asyncio.Semaphore(settings.http_concurrency)

    async def _plan_levels(self, request: FetchRequest, domain: str) -> list[int]:
        config = self._registry.for_url(request.url)
        start = config.start_level if config else 1
        ceiling = min(config.max_level if config else 3, self._settings.fetch_max_level)
        if UNBLOCKER_LEVEL in self._fetchers:
            ceiling = UNBLOCKER_LEVEL
        if request.min_level is not None:
            start = request.min_level
        if request.max_level is not None:
            ceiling = min(ceiling, request.max_level)
        remembered = await self._metrics.remembered_level(domain)
        if remembered is not None and remembered > start and request.min_level is None:
            start = min(remembered, ceiling)
        levels = [lvl for lvl in range(start, max(start, ceiling) + 1) if lvl in self._fetchers]
        if request.public_only and config is None:
            levels = [GUARDED_LEVEL] if GUARDED_LEVEL in self._fetchers else []
        if not request.allow_escalation:
            levels = levels[:1]
        return levels

    async def fetch(self, request: FetchRequest) -> FetchResult:
        if request.crawl and self._robots is not None and not await self._robots.allowed(request.url):
            log.info("fetch_robots_disallowed", url=request.url)
            return FetchResult(
                url=request.url,
                final_url=request.url,
                status=0,
                body="",
                level=-1,
                fetched_at=datetime.now(UTC),
                error="robots_disallowed",
            )
        domain = domain_of(request.url)
        section = _section(request.url)
        if request.allow_escalation and (
            await self._metrics.is_blocked(domain) or await self._metrics.is_blocked(section)
        ):
            log.info("fetch_domain_cooling_down", domain=domain, url=request.url)
            return FetchResult(
                url=request.url,
                final_url=request.url,
                status=0,
                body="",
                level=-1,
                fetched_at=datetime.now(UTC),
                blocked=True,
                error="domain_blocked_cooldown",
            )
        config = self._registry.for_url(request.url)
        rps = (config.rps if config else DEFAULT_RPS) * await self._metrics.allowed_share(domain)
        burst = config.burst if config else DEFAULT_BURST
        levels = await self._plan_levels(request, domain)
        retries = config.block_retries if config and levels and request.allow_escalation else 0
        levels = levels + [levels[-1]] * retries if retries else levels
        proxy = self._proxy.session_for(domain)
        cookies = await self._cookies.load(domain, proxy.session_id)
        if (
            cookies is not None
            and request.allow_escalation
            and levels
            and levels[0] > COOKIE_REUSE_LEVEL
            and COOKIE_REUSE_LEVEL in self._fetchers
        ):
            levels = [COOKIE_REUSE_LEVEL, *levels]

        attempts: list[dict[str, object]] = []
        last: FetchResult | None = None
        repeated = False
        total_cost = 0.0
        for index, level in enumerate(levels):
            if index and levels[index - 1] == level and config is not None:
                await asyncio.sleep(config.block_retry_delay_s * index)
            fetcher = self._fetchers[level]
            use_cookies = cookies if level == COOKIE_REUSE_LEVEL else None
            try:
                if request.crawl:
                    await self._limiter.acquire(f"crawl:{domain}", rps * CRAWL_RATE_SHARE, 1)
                elif request.image_languages:
                    await self._limiter.acquire(f"images:{domain}", IMAGES_PER_S, IMAGES_BURST)
                else:
                    await self._limiter.acquire(domain, rps * (1 - CRAWL_RATE_SHARE), burst)
            except TimeoutError as exc:
                log.warning("fetch_rate_limited", domain=domain, url=request.url)
                attempts.append({"level": level, "outcome": "rate_limited", "error": str(exc)})
                break
            started = time.monotonic()
            try:
                async with self._browser_slots if level in BROWSER_LEVELS else self._http_slots:
                    started = time.monotonic()
                    result, harvested = await asyncio.wait_for(
                        fetcher.fetch(request, proxy, use_cookies, self._settings.fetch_timeout_s),
                        timeout=self._settings.fetch_timeout_s + 30,
                    )
            except TimeoutError:
                attempts.append({"level": level, "fetcher": fetcher.name, "outcome": "timeout"})
                await self._metrics.record(domain, level, "error", int((time.monotonic() - started) * 1000))
                continue
            total_cost += result.cost_usd + self._proxy_cost(proxy.url, result.bytes_downloaded)
            outcome = _outcome(result)
            await self._metrics.record(domain, level, outcome, result.elapsed_ms)
            attempts.append(
                {
                    "level": level,
                    "fetcher": fetcher.name,
                    "outcome": outcome,
                    "status": result.status,
                    "block_reason": result.block_reason,
                    "error": result.error,
                    "cookies": use_cookies is not None,
                }
            )
            log.info(
                "fetch_attempt",
                domain=domain,
                level=level,
                outcome=outcome,
                status=result.status,
                elapsed_ms=result.elapsed_ms,
            )
            last = result
            if result.status == TOO_MANY_REQUESTS:
                pause = min(result.retry_after_s or TOO_FAST_PAUSE_S, MAX_TOO_FAST_PAUSE_S)
                await self._metrics.mark_blocked(domain, max(pause, 1))
                await self._metrics.mark_too_fast(domain)
                break
            if (
                level < BROWSER_LEVEL
                and not repeated
                and _is_transient(result)
                and (index == len(levels) - 1 or _error_name(result) not in TIMEOUT_ERRORS)
            ):
                repeated = True
                levels.insert(index + 1, level)
            elif _error_name(result) in TERMINAL_ERRORS:
                break
            if outcome == "ok" or result.status in MISSING_STATUSES:
                if harvested is not None:
                    await self._cookies.save(domain, harvested)
                if outcome == "ok" and await self._needs_browser_first(domain, level, attempts):
                    await self._metrics.remember_level(domain, level)
                break
            if use_cookies is not None and result.blocked:
                await self._cookies.invalidate(domain, proxy.session_id)
            if result.blocked and proxy.url:
                self._proxy.mark_bad(proxy)
                proxy = self._proxy.session_for(domain)

        tried_levels = {a.get("level") for a in attempts}
        if (
            request.allow_escalation
            and len(tried_levels) > 1
            and attempts
            and all(a.get("outcome") == "blocked" for a in attempts)
        ):
            await self._metrics.mark_blocked(domain, BLOCKED_DOMAIN_COOLDOWN_S)
        if last is not None and last.blocked and config is not None and config.block_pause_s:
            await self._metrics.mark_blocked(section, config.block_pause_s)
        if last is not None and last.ok:
            check = await asyncio.to_thread(script_check, last.body, last.content_type)
            if check is not None:
                last = last.model_copy(update={"blocked": True, "block_reason": check})
        if last is not None and last.ok and request.public_only and request.run_scripts is not False:
            last = await self._with_scripts_run(request, last, proxy)
        if last is None:
            last = FetchResult(
                url=request.url,
                final_url=request.url,
                status=0,
                body="",
                level=levels[0] if levels else -1,
                fetched_at=datetime.now(UTC),
                error=str(attempts[-1].get("outcome")) if attempts else "no_fetch_level_available",
            )
        last.attempts = attempts
        last.cost_usd = total_cost
        return last

    async def _needs_browser_first(self, domain: str, level: int, attempts: list[dict[str, object]]) -> bool:
        if level < BROWSER_LEVEL:
            await self._metrics.forget_rescues(domain)
            return False
        if any(a.get("outcome") == "blocked" for a in attempts):
            return True
        return len(attempts) > 1 and await self._metrics.count_rescue(domain) >= RESCUES_BEFORE_BROWSER_FIRST

    async def _with_scripts_run(
        self, request: FetchRequest, page: FetchResult, proxy: ProxySession
    ) -> FetchResult:
        renderer = self._fetchers.get(BROWSER_LEVEL)
        if not isinstance(renderer, ScriptRenderer) or page.status != 200:
            return page
        if not request.run_scripts and not await asyncio.to_thread(
            needs_javascript, page.body, page.content_type
        ):
            return page
        async with self._browser_slots:
            rendered = await renderer.render_guarded(page, proxy, self._settings.fetch_timeout_s)
        log.info("page_scripts_run", url=request.url, ok=rendered.ok, error=rendered.error)
        if request.run_scripts:
            return rendered if rendered.ok else page
        text, rendered_text = await asyncio.gather(
            asyncio.to_thread(visible_text, page.body), asyncio.to_thread(visible_text, rendered.body)
        )
        return rendered if rendered.ok and len(rendered_text) > len(text) else page

    def _proxy_cost(self, proxy_url: str | None, bytes_downloaded: int) -> float:
        if not proxy_url or not self._settings.proxy_cost_per_gb_usd:
            return 0.0
        return bytes_downloaded / 1e9 * self._settings.proxy_cost_per_gb_usd

    async def close(self) -> None:
        for fetcher in self._fetchers.values():
            close = getattr(fetcher, "close", None)
            if close is not None:
                await close()


def _section(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.hostname}/{'/'.join(parts.path.strip('/').split('/')[:2])}"


def _is_transient(result: FetchResult) -> bool:
    if result.error:
        return _error_name(result) in TRANSIENT_ERRORS
    return result.status in TRANSIENT_STATUSES


def _error_name(result: FetchResult) -> str:
    return (result.error or "").split(":")[0]


def _outcome(result: FetchResult) -> str:
    if result.error:
        return "error"
    if result.blocked:
        return "blocked"
    if result.ok:
        return "ok"
    return "http_error"
