import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote_plus

from sqlalchemy import delete
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pds.api.auth import presented_key, split_mcp_key
from pds.db.models import ApiCall
from pds.db.session import Database
from pds.observability import get_logger

log = get_logger(__name__)

MAX_REQUEST_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 2_000_000
MAX_ERROR_CHARS = 2000
RETENTION = timedelta(days=30)
CLEANUP_EVERY_S = 3600
SKIPPED_PREFIXES = ("/admin", "/docs", "/redoc", "/openapi.json", "/favicon.ico", "/healthz")
_current_call: ContextVar[str | None] = ContextVar("current_api_call", default=None)


def fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def channel_of(path: str) -> str:
    if path == "/mcp" or path.startswith("/mcp/"):
        return "mcp"
    if path == "/" or path.startswith(("/ui", "/review")):
        return "ui"
    return "api"


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def mcp_tool(request: bytes) -> str:
    payload = _json(request)
    message = payload[0] if isinstance(payload, list) and payload else payload
    if not isinstance(message, dict):
        return "mcp"
    method = str(message.get("method") or "mcp")
    raw_params = message.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
    if method == "tools/call":
        return str(params.get("name") or method)
    if method == "prompts/get":
        return f"prompt:{params.get('name')}"
    return method


def error_of(channel: str, status: int, response: bytes) -> str | None:
    payload = _json(response)
    if status >= 400:
        detail = payload.get("detail") if isinstance(payload, dict) else None
        text = (
            json.dumps(detail, ensure_ascii=False)
            if detail is not None
            else response.decode("utf-8", "replace")
        )
        return (text or f"HTTP {status}")[:MAX_ERROR_CHARS]
    if channel == "mcp" and isinstance(payload, dict):
        if isinstance(payload.get("error"), dict):
            return str(payload["error"].get("message") or payload["error"])[:MAX_ERROR_CHARS]
        result = payload.get("result")
        if isinstance(result, dict) and result.get("isError"):
            content = result.get("content") or [{}]
            return str(content[0].get("text") if isinstance(content[0], dict) else content)[:MAX_ERROR_CHARS]
    return None


def client_ip(scope: Scope, headers: Headers) -> str | None:
    forwarded = headers.get("cf-connecting-ip") or headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded:
        return forwarded
    client = scope.get("client")
    return str(client[0]) if client else None


@dataclass
class _Capture:
    request: bytearray = field(default_factory=bytearray)
    response: bytearray = field(default_factory=bytearray)
    status: int = 0
    truncated: bool = False


class CallRecorder:
    def __init__(
        self,
        app: ASGIApp,
        database: Callable[[], Database | None],
        keys: list[str],
        on_ready: Callable[["CallRecorder"], None] | None = None,
    ) -> None:
        self._app = app
        self._database = database
        self._keys = set(keys)
        self._pending: set[asyncio.Task[None]] = set()
        self._last_cleanup = 0.0
        if on_ready is not None:
            on_ready(self)

    async def flush(self) -> None:
        while self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)

    def _client_key(self, path: str, headers: Headers) -> str | None:
        in_path = split_mcp_key(path)
        key = in_path[0] if in_path else presented_key(headers)
        return fingerprint(key) if key and key in self._keys else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or path.startswith(SKIPPED_PREFIXES):
            await self._app(scope, receive, send)
            return
        capture = _Capture()
        call_id = uuid.uuid4().hex
        parent = _current_call.get()
        token = _current_call.set(call_id)

        async def recording_receive() -> Message:
            message = await receive()
            if message["type"] == "http.request" and len(capture.request) < MAX_REQUEST_BYTES:
                capture.request.extend(message.get("body", b"")[: MAX_REQUEST_BYTES - len(capture.request)])
            return message

        async def recording_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                capture.status = int(message["status"])
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                room = MAX_RESPONSE_BYTES - len(capture.response)
                capture.response.extend(chunk[: max(room, 0)])
                capture.truncated = capture.truncated or len(chunk) > room
            await send(message)

        started = time.monotonic()
        failure: str | None = None
        try:
            await self._app(scope, recording_receive, recording_send)
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_CHARS]
            capture.status = capture.status or 500
            raise
        finally:
            _current_call.reset(token)
            self._schedule(scope, capture, call_id, parent, int((time.monotonic() - started) * 1000), failure)

    def _schedule(
        self,
        scope: Scope,
        capture: _Capture,
        call_id: str,
        parent: str | None,
        duration_ms: int,
        failure: str | None,
    ) -> None:
        headers = Headers(scope=scope)
        raw_path = scope.get("path", "")
        in_path = split_mcp_key(raw_path)
        path = "/mcp/***" + in_path[1][len("/mcp") :] if in_path else raw_path
        query = scope.get("query_string", b"").decode("latin-1")
        channel = channel_of(raw_path)
        authorized = capture.status != 401
        request = bytes(capture.request) if authorized else b""
        response = bytes(capture.response) if authorized else b""
        error = failure or error_of(channel, capture.status, bytes(capture.response))
        call = ApiCall(
            call_id=call_id,
            parent_call_id=parent,
            created_at=datetime.now(UTC),
            channel=channel,
            method=str(scope.get("method", "")),
            path=path,
            tool=(mcp_tool(request) if channel == "mcp" else raw_path if not in_path else "mcp")[:80],
            status=capture.status,
            is_error=error is not None,
            error=error,
            duration_ms=duration_ms,
            client_key=self._client_key(raw_path, headers),
            client_ip=client_ip(scope, headers),
            user_agent=headers.get("user-agent"),
            request_body=request.decode("utf-8", "replace") or (unquote_plus(query) if authorized else ""),
            response_body=response.decode("utf-8", "replace"),
            response_truncated=capture.truncated,
        )
        task = asyncio.ensure_future(self._save(call))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _save(self, call: ApiCall) -> None:
        database = self._database()
        if database is None:
            return
        try:
            async with database.session() as session:
                session.add(call)
                if time.monotonic() - self._last_cleanup > CLEANUP_EVERY_S:
                    self._last_cleanup = time.monotonic()
                    await session.execute(
                        delete(ApiCall).where(ApiCall.created_at < datetime.now(UTC) - RETENTION)
                    )
        except Exception as exc:
            log.warning("api_call_not_recorded", path=call.path, error=f"{type(exc).__name__}: {exc}")
