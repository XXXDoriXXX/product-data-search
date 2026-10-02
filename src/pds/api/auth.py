import base64
import binascii
import hmac

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

OPEN_PATHS = frozenset({"/healthz"})
CHALLENGE = {"WWW-Authenticate": 'Basic realm="product-data-search", charset="UTF-8"'}


def parse_keys(raw: str) -> list[str]:
    return [key.strip() for key in raw.split(",") if key.strip()]


def presented_key(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip()
    if scheme.lower() == "basic" and value:
        try:
            decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
        return decoded.partition(":")[2] or None
    return request.headers.get("x-api-key")


class ApiKeyMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, keys: list[str]) -> None:
        super().__init__(app)
        self._keys = [key.encode("utf-8") for key in keys]

    def _allowed(self, key: str | None) -> bool:
        if key is None:
            return False
        candidate = key.encode("utf-8")
        return any(hmac.compare_digest(candidate, known) for known in self._keys)

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.url.path in OPEN_PATHS or self._allowed(presented_key(request)):
            return await call_next(request)
        return JSONResponse({"detail": "missing or invalid API key"}, status_code=401, headers=CHALLENGE)
