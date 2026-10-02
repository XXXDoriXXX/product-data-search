import base64
import binascii
import hmac

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

OPEN_PATHS = frozenset({"/healthz"})
MCP_PATH = "/mcp"
CHALLENGE = {"WWW-Authenticate": 'Basic realm="product-data-search", charset="UTF-8"'}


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


class ApiKeyMiddleware:
    def __init__(self, app: ASGIApp, keys: list[str]) -> None:
        self._app = app
        self._keys = [key.encode("utf-8") for key in keys]

    def _allowed(self, key: str | None) -> bool:
        if not key:
            return False
        candidate = key.encode("utf-8")
        return any(hmac.compare_digest(candidate, known) for known in self._keys)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS:
            await self._app(scope, receive, send)
            return
        in_path = split_mcp_key(scope["path"])
        if in_path is not None and self._allowed(in_path[0]):
            path = in_path[1]
            await self._app({**scope, "path": path, "raw_path": path.encode("utf-8")}, receive, send)
            return
        if self._allowed(presented_key(Headers(scope=scope))):
            await self._app(scope, receive, send)
            return
        response = JSONResponse({"detail": "missing or invalid API key"}, status_code=401, headers=CHALLENGE)
        await response(scope, receive, send)
