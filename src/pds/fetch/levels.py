import asyncio
import base64
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx

from pds.domain import FetchRequest, FetchResult
from pds.extract.ocr import image_text, is_image
from pds.extract.pdf import PDF_MAGIC, pdf_text
from pds.fetch.base import HarvestedCookies, ProxySession
from pds.fetch.blocking import detect_block
from pds.fetch.guard import AddressPolicy, UnsafeUrl
from pds.observability import get_logger
from pds.registry import domain_of

log = get_logger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
    "Accept-Language": "uk-UA,uk;q=0.9,ru;q=0.6,en;q=0.5",
}
MAX_GUARDED_REDIRECTS = 5
BINARY_PROBE_BYTES = 1024
META_CHARSET_PROBE_BYTES = 2048
_META_CHARSET_RE = re.compile(rb"charset\s*=\s*[\"']?([a-z0-9_-]{3,20})", re.I)
UTF16_MARKS = (b"\xff\xfe", b"\xfe\xff")
NETWORK_IDLE_MS = 8000
BROWSER_CLOSE_S = 10
NO_DIRECT_NETWORK = {"server": "http://127.0.0.1:9", "bypass": "<-loopback>"}
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
BLOCKED_RESOURCE_TYPES = frozenset({"image", "font", "media"})
MAX_CAPTURED_JSON_BYTES = 2_000_000
SCRIPT_RESOURCE_TYPES = frozenset({"document", "script", "xhr", "fetch"})
BROWSER_OWNED_HEADERS = frozenset({"host", "user-agent", "accept-encoding", "connection", "content-length"})
TRANSPORT_HEADERS = frozenset({"content-encoding", "content-length", "transfer-encoding", "set-cookie"})


class TooManyRedirects(Exception):
    pass


def _decode_text(content: bytes, content_type: str, fallback: str) -> str:
    if "charset=" in content_type.lower() or "html" not in content_type.lower():
        return fallback
    match = _META_CHARSET_RE.search(content[:META_CHARSET_PROBE_BYTES])
    if not match:
        return fallback
    charset = match.group(1).decode("ascii", errors="ignore").lower()
    if charset in ("utf-8", "utf8"):
        return fallback
    try:
        return content.decode(charset, errors="replace")
    except LookupError:
        return fallback


async def _loaded(
    request: FetchRequest, level: int, started: float, content: bytes, text: str, response: Any
) -> FetchResult:
    error = None
    content_type = response.headers.get("content-type", "")
    body = _decode_text(content, content_type, text)
    if request.binary:
        body = base64.b64encode(content).decode("ascii")
    elif content.startswith(PDF_MAGIC):
        body = await pdf_text(content)
        error = None if body else "pdf_without_text"
    elif request.image_languages and is_image(content):
        body = await image_text(content, request.image_languages)
        error = None if body else "image_without_text"
    elif b"\x00" in content[:BINARY_PROBE_BYTES] and not content.startswith(UTF16_MARKS):
        body, error = "", "not_a_text_page"
    return _result(
        request,
        level,
        started,
        status=response.status_code,
        body=body,
        content_type=content_type,
        final_url=str(response.url),
        error=error,
    ).model_copy(update={"retry_after_s": _seconds(response.headers.get("retry-after"))})


def _seconds(value: str | None) -> int | None:
    return int(value) if value is not None and value.isdecimal() and len(value) < 10 else None


def _result(
    request: FetchRequest,
    level: int,
    started: float,
    status: int = 0,
    body: str = "",
    content_type: str = "",
    final_url: str | None = None,
    error: str | None = None,
    captured_json: list[dict[str, Any]] | None = None,
) -> FetchResult:
    block = detect_block(status, body, content_type) if error is None and not request.binary else None
    return FetchResult(
        url=request.url,
        final_url=final_url or request.url,
        status=status,
        body=body,
        content_type=content_type,
        level=level,
        fetched_at=datetime.now(UTC),
        elapsed_ms=int((time.monotonic() - started) * 1000),
        bytes_downloaded=len(body.encode("utf-8", errors="ignore")),
        blocked=block is not None,
        block_reason=block,
        error=error,
        captured_json=captured_json or [],
    )


class HttpxFetcher:
    level = 0
    name = "httpx"

    def __init__(self) -> None:
        self._clients: dict[str | None, httpx.AsyncClient] = {}

    def _client(self, proxy: ProxySession, timeout_s: float) -> httpx.AsyncClient:
        client = self._clients.get(proxy.url)
        if client is None:
            client = httpx.AsyncClient(
                proxy=proxy.url,
                follow_redirects=True,
                timeout=timeout_s,
                headers=DEFAULT_HEADERS,
                http2=False,
            )
            self._clients[proxy.url] = client
        return client

    async def fetch(
        self,
        request: FetchRequest,
        proxy: ProxySession,
        cookies: HarvestedCookies | None,
        timeout_s: float,
    ) -> tuple[FetchResult, HarvestedCookies | None]:
        started = time.monotonic()
        headers = dict(request.headers)
        if cookies:
            headers["User-Agent"] = cookies.user_agent
        try:
            response = await self._client(proxy, timeout_s).request(
                request.method,
                request.url,
                headers=headers,
                content=request.body,
                cookies=cookies.cookies if cookies else None,
                timeout=timeout_s,
            )
        except httpx.HTTPError as exc:
            return _result(request, self.level, started, error=f"{type(exc).__name__}: {exc}"), None
        return await _loaded(request, self.level, started, response.content, response.text, response), None

    async def close(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()


class CurlCffiFetcher:
    level = 1
    name = "curl_cffi"

    def __init__(self, impersonate: str = "chrome", policy: AddressPolicy | None = None) -> None:
        self._impersonate = impersonate
        self._policy = policy or AddressPolicy()

    async def respond(
        self,
        request: FetchRequest,
        proxy: ProxySession,
        cookies: HarvestedCookies | None,
        timeout_s: float,
    ) -> Any:
        from curl_cffi import CurlOpt
        from curl_cffi.requests import AsyncSession

        headers = {"Accept-Language": DEFAULT_HEADERS["Accept-Language"], **request.headers}
        if cookies:
            headers["User-Agent"] = cookies.user_agent
            headers.update(cookies.headers)
        url = request.url
        pin_to_address = request.public_only and proxy.url is None
        given: dict[str, dict[str, str]] = {}
        for _ in range(MAX_GUARDED_REDIRECTS + 1):
            options: dict[CurlOpt, object] = {}
            if pin_to_address:
                target = await self._policy.pin(url)
                options[CurlOpt.RESOLVE] = target.curl_resolve()
            async with AsyncSession(
                impersonate=self._impersonate, proxy=proxy.url, timeout=timeout_s, curl_options=options
            ) as session:
                response = await session.request(
                    request.method,
                    url,
                    headers=headers,
                    cookies={**(cookies.cookies if cookies else {}), **given.get(domain_of(url), {})},
                    data=request.body,
                    allow_redirects=not request.public_only,
                )
            location = response.headers.get("location")
            if not request.public_only or response.status_code not in REDIRECT_STATUSES or not location:
                return response
            given.setdefault(domain_of(url), {}).update(response.cookies.get_dict())
            url = urljoin(url, location)
        raise TooManyRedirects

    async def fetch(
        self,
        request: FetchRequest,
        proxy: ProxySession,
        cookies: HarvestedCookies | None,
        timeout_s: float,
    ) -> tuple[FetchResult, HarvestedCookies | None]:
        from curl_cffi.requests.exceptions import RequestException

        started = time.monotonic()
        try:
            response = await self.respond(request, proxy, cookies, timeout_s)
        except TooManyRedirects:
            return _result(request, self.level, started, error="too_many_redirects"), None
        except UnsafeUrl as exc:
            return _result(request, self.level, started, error=f"unsafe_url: {exc}"), None
        except RequestException as exc:
            return _result(request, self.level, started, error=f"{type(exc).__name__}: {exc}"), None
        return await _loaded(request, self.level, started, response.content, response.text, response), None

    async def close(self) -> None:
        return None


class BrowserFetcher(ABC):
    level = 2
    name = "browser"
    challenge_wait_s = 20.0

    def __init__(self, headless: bool = True) -> None:
        self._headless = headless
        self._browser: Any = None
        self._lock = asyncio.Lock()

    @abstractmethod
    async def _launch(self) -> Any: ...

    async def _ensure_browser(self) -> Any:
        async with self._lock:
            if self._browser is None or not self._browser.is_connected():
                await _finished(self._start())
        return self._browser

    async def _start(self) -> None:
        self._browser = await self._launch()

    async def fetch(
        self,
        request: FetchRequest,
        proxy: ProxySession,
        cookies: HarvestedCookies | None,
        timeout_s: float,
    ) -> tuple[FetchResult, HarvestedCookies | None]:
        started = time.monotonic()
        try:
            browser = await self._ensure_browser()
        except Exception as exc:
            return _result(request, self.level, started, error=f"launch_failed: {exc}"), None
        context_args: dict[str, Any] = {"locale": "uk-UA", "timezone_id": "Europe/Kyiv"}
        if proxy.url:
            context_args["proxy"] = _playwright_proxy(proxy.url)
        context = await _finished(browser.new_context(**context_args), _close_browser)
        captured: list[dict[str, Any]] = []
        pending: list[asyncio.Task[None]] = []
        try:
            await context.route("**/*", _block_heavy_resources)
            page = await context.new_page()
            if request.capture_json:
                page.on(
                    "response",
                    lambda response: pending.append(asyncio.ensure_future(_capture(response, captured))),
                )
            response = await page.goto(request.url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
            status = response.status if response is not None else 0
            body = await page.content()
            deadline = time.monotonic() + self.challenge_wait_s
            while detect_block(status, body, "text/html") and time.monotonic() < deadline:
                await asyncio.sleep(1.0)
                body = await page.content()
                if not detect_block(200, body, "text/html"):
                    status = 200
            if request.render_wait_selector:
                try:
                    await page.wait_for_selector(request.render_wait_selector, timeout=8000)
                except Exception as exc:
                    log.info("render_wait_selector_missing", url=request.url, error=str(exc))
            try:
                await page.wait_for_load_state("networkidle", timeout=5000)
            except Exception as exc:
                log.debug("networkidle_timeout", url=request.url, error=str(exc))
            body = await page.content()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            user_agent = await page.evaluate("() => navigator.userAgent")
            host = urlsplit(page.url).hostname or ""
            jar = await context.cookies()
            harvested = HarvestedCookies(
                cookies={c["name"]: c["value"] for c in jar if _cookie_matches(c.get("domain", ""), host)},
                user_agent=user_agent,
                proxy_session_id=proxy.session_id,
            )
            result = _result(
                request,
                self.level,
                started,
                status=status,
                body=body,
                content_type="text/html",
                final_url=page.url,
                captured_json=captured,
            )
            return result, harvested if result.ok and harvested.cookies else None
        except Exception as exc:
            return _result(request, self.level, started, error=f"{type(exc).__name__}: {exc}"), None
        finally:
            await context.close()

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None


def _cookie_matches(cookie_domain: str, host: str) -> bool:
    cookie_domain = cookie_domain.lstrip(".")
    return bool(cookie_domain) and (host == cookie_domain or host.endswith("." + cookie_domain))


def _playwright_proxy(url: str) -> dict[str, str]:
    parts = urlsplit(url)
    proxy = {"server": f"{parts.scheme}://{parts.hostname}:{parts.port}"}
    if parts.username:
        proxy["username"] = parts.username
    if parts.password:
        proxy["password"] = parts.password
    return proxy


async def _finished[T](
    work: Coroutine[Any, Any, T], discard: Callable[[T], Awaitable[None]] | None = None
) -> T:
    task = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        if discard is not None and not task.cancelled() and task.exception() is None:
            await discard(task.result())
        raise


async def _close_browser(browser: Any) -> None:
    try:
        async with asyncio.timeout(BROWSER_CLOSE_S):
            await browser.close()
    except Exception as exc:
        log.warning("guarded_browser_close_failed", error=f"{type(exc).__name__}: {exc}")


async def _refuse_web_socket(socket: Any) -> None:
    await socket.close()


async def _block_heavy_resources(route: Any) -> None:
    if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
        await route.abort()
    else:
        await route.continue_()


async def _capture(response: Any, sink: list[dict[str, Any]]) -> None:
    content_type = (response.headers or {}).get("content-type", "")
    if "json" not in content_type:
        return
    try:
        body = await response.text()
    except Exception as exc:
        log.debug("json_body_unavailable", url=response.url, error=str(exc))
        return
    if len(body) <= MAX_CAPTURED_JSON_BYTES:
        sink.append(
            {
                "url": response.url,
                "status": response.status,
                "method": response.request.method,
                "post_data": response.request.post_data,
                "body": body,
            }
        )


class PatchrightFetcher(BrowserFetcher):
    level = 2
    name = "patchright"

    def __init__(self, headless: bool = True, loader: CurlCffiFetcher | None = None) -> None:
        super().__init__(headless)
        self._loader = loader or CurlCffiFetcher()
        self._playwright: Any = None
        self._playwright_lock = asyncio.Lock()

    async def _launch(self) -> Any:
        return await (await self._chromium()).launch(headless=self._headless)

    async def _chromium(self) -> Any:
        from patchright.async_api import async_playwright

        async with self._playwright_lock:
            if self._playwright is None:
                await _finished(self._start_playwright(async_playwright()))
        return self._playwright.chromium

    async def _start_playwright(self, playwright: Any) -> None:
        self._playwright = await playwright.start()

    async def _launch_guarded(self) -> Any:
        return await (await self._chromium()).launch(
            headless=self._headless,
            chromium_sandbox=True,
            proxy=NO_DIRECT_NETWORK,
            args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
        )

    async def render_guarded(self, page: FetchResult, proxy: ProxySession, timeout_s: float) -> FetchResult:
        started = time.monotonic()
        request = FetchRequest(url=page.final_url, public_only=True)
        initial_body = page.body.encode("utf-8") if page.body else None

        async def serve(route: Any) -> None:
            nonlocal initial_body
            asked = route.request
            if (
                initial_body is not None
                and asked.resource_type == "document"
                and asked.method == "GET"
                and asked.url == request.url
            ):
                body = initial_body
                initial_body = None
                await route.fulfill(
                    status=page.status or 200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    body=body,
                )
                return
            await self._serve_guarded(route, proxy, timeout_s)

        try:
            browser = await _finished(self._launch_guarded(), _close_browser)
        except Exception as exc:
            return _result(request, self.level, started, error=f"launch_failed: {exc}")
        try:
            async with asyncio.timeout(timeout_s + NETWORK_IDLE_MS / 1000):
                context = await browser.new_context(
                    locale="uk-UA", timezone_id="Europe/Kyiv", service_workers="block"
                )
                await context.route("**/*", serve)
                await context.route_web_socket("**/*", _refuse_web_socket)
                tab = await context.new_page()
                response = await tab.goto(
                    request.url, wait_until="domcontentloaded", timeout=timeout_s * 1000
                )
                try:
                    await tab.wait_for_load_state("networkidle", timeout=NETWORK_IDLE_MS)
                except Exception as exc:
                    log.debug("networkidle_timeout", url=request.url, error=str(exc))
                return _result(
                    request,
                    self.level,
                    started,
                    status=response.status if response is not None else 0,
                    body=await tab.content(),
                    content_type="text/html",
                    final_url=tab.url,
                ).model_copy(update={"url": page.url})
        except Exception as exc:
            return _result(request, self.level, started, error=f"{type(exc).__name__}: {exc}")
        finally:
            await _close_browser(browser)

    async def _serve_guarded(self, route: Any, proxy: ProxySession, timeout_s: float) -> None:
        asked = route.request
        if asked.resource_type not in SCRIPT_RESOURCE_TYPES:
            await route.abort()
            return
        try:
            response = await self._loader.respond(
                FetchRequest(
                    url=asked.url,
                    method=asked.method,
                    headers={
                        k: v for k, v in asked.headers.items() if k.lower() not in BROWSER_OWNED_HEADERS
                    },
                    body=asked.post_data,
                    public_only=True,
                ),
                proxy,
                None,
                timeout_s,
            )
        except Exception as exc:
            log.debug("page_resource_failed", url=asked.url, error=f"{type(exc).__name__}: {exc}")
            await route.abort()
            return
        await route.fulfill(
            status=response.status_code,
            headers={k: v for k, v in response.headers.items() if k.lower() not in TRANSPORT_HEADERS and v},
            body=response.content,
        )

    async def close(self) -> None:
        await super().close()
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None


class CamoufoxFetcher(BrowserFetcher):
    level = 3
    name = "camoufox"

    def __init__(self, headless: bool = True) -> None:
        super().__init__(headless)
        self._manager: Any = None

    async def _launch(self) -> Any:
        from camoufox.async_api import AsyncCamoufox

        self._manager = AsyncCamoufox(
            headless=self._headless, locale="uk-UA", block_images=True, i_know_what_im_doing=True
        )
        return await self._manager.__aenter__()

    async def close(self) -> None:
        if self._manager is not None:
            await self._manager.__aexit__(None, None, None)
            self._manager = None
            self._browser = None


class UnblockerFetcher:
    level = 4
    name = "unblocker"

    def __init__(self, url_template: str, api_key: str | None, cost_per_request_usd: float) -> None:
        if "{url}" not in url_template:
            raise ValueError("UNBLOCKER_URL must contain {url}")
        self._template = url_template
        self._api_key = api_key or ""
        self._cost = cost_per_request_usd
        self._client = httpx.AsyncClient(follow_redirects=True)

    async def fetch(
        self,
        request: FetchRequest,
        proxy: ProxySession,
        cookies: HarvestedCookies | None,
        timeout_s: float,
    ) -> tuple[FetchResult, HarvestedCookies | None]:
        started = time.monotonic()
        target = self._template.format(url=quote(request.url, safe=""), api_key=self._api_key)
        try:
            response = await self._client.get(target, timeout=max(timeout_s, 60))
        except httpx.HTTPError as exc:
            result = _result(request, self.level, started, error=f"{type(exc).__name__}: {exc}")
        else:
            result = _result(
                request,
                self.level,
                started,
                status=response.status_code,
                body=response.text,
                content_type=response.headers.get("content-type", ""),
            )
        result.cost_usd = self._cost
        return result, None

    async def close(self) -> None:
        await self._client.aclose()
