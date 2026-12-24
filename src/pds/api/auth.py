import base64
import binascii
import hmac
from collections.abc import Callable
from contextvars import ContextVar
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pds.api.keys import KeyStore, fingerprint

OPEN_PATHS = frozenset({"/healthz", "/healthz/services"})
_INNER_CALL = "pds.inner_call"
_first_caller: ContextVar[dict[str, str] | None] = ContextVar("first_caller", default=None)
MCP_PATH = "/mcp"
ADMIN_PATH = "/admin"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CHALLENGE = {"WWW-Authenticate": 'Basic realm="product-data-search", charset="UTF-8"'}


def inner_app(app: Callable[[], ASGIApp]) -> ASGIApp:
    async def call(scope: Scope, receive: Receive, send: Send) -> None:
        await app()({**scope, _INNER_CALL: True}, receive, send)

    return call


def parse_keys(raw: str) -> list[str]:
    return [key.strip() for key in raw.split(",") if key.strip()]


def presented_key(headers: Headers) -> str | None:
    scheme, _, value = headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip()
    if scheme.lower() == "basic" and value:
        try:
            decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
        return decoded.partition(":")[2] or None
    return headers.get("x-api-key")


def split_mcp_key(path: str) -> tuple[str, str] | None:
    if not path.startswith(MCP_PATH + "/"):
        return None
    key, _, rest = path[len(MCP_PATH) + 1 :].partition("/")
    return (key, MCP_PATH + (f"/{rest}" if rest else "")) if key else None


def same_origin(scope: Scope) -> bool:
    if scope.get("method", "GET") in SAFE_METHODS:
        return True
    headers = Headers(scope=scope)
    source = headers.get("origin") or headers.get("referer")
    if not source:
        return True
    return urlsplit(source).netloc == headers.get("host", "")


class ApiKeyMiddleware:
    def __init__(self, app: ASGIApp, keys: list[str], store: KeyStore | None = None) -> None:
        self._app = app
        self._keys = [key.encode("utf-8") for key in keys]
        self._store = store

    def _is_admin(self, key: str | None) -> bool:
        if not key:
            return False
        candidate = key.encode("utf-8")
        return any(hmac.compare_digest(candidate, known) for known in self._keys)

    async def _role(self, key: str | None) -> str | None:
        if self._is_admin(key):
            return "admin"
        if key and self._store is not None and await self._store.user_name(key) is not None:
            return "user"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS:
            await self._app(scope, receive, send)
            return
        in_path = split_mcp_key(scope["path"])
        key = in_path[0] if in_path is not None else None
        role = await self._role(key) if key is not None else None
        if role is not None and in_path is not None:
            path = in_path[1]
            scope = {**scope, "path": path, "raw_path": path.encode("utf-8")}
        else:
            key = presented_key(Headers(scope=scope))
            role = await self._role(key)
        if role is None:
            response = JSONResponse(
                {"detail": "missing or invalid API key"}, status_code=401, headers=CHALLENGE
            )
            await response(scope, receive, send)
            return
        if role != "admin" and scope["path"].startswith(ADMIN_PATH):
            await JSONResponse({"detail": "this key cannot open the admin"}, status_code=403)(
                scope, receive, send
            )
            return
        if scope["path"].startswith(ADMIN_PATH) and not same_origin(scope):
            await JSONResponse({"detail": "cross-site admin request"}, status_code=403)(scope, receive, send)
            return
        caller = {"role": role, "client_key": fingerprint(key or "")}
        if _INNER_CALL in scope:
            caller = _first_caller.get() or caller
        token = _first_caller.set(caller)
        try:
            await self._app({**scope, "state": {**scope.get("state", {}), **caller}}, receive, send)
        finally:
            _first_caller.reset(token)
