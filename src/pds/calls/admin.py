import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import Select, func, or_, select

from pds.api.keys import FINGERPRINT_CHARS, KeyStore
from pds.calls.clients import ClientHealth, clients_health
from pds.calls.recorder import CallRecorder
from pds.db.models import ApiCall
from pds.db.session import Database

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'none'; style-src 'unsafe-inline'; img-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
PREVIEW_CHARS = 300
DEFAULT_LIMIT = 100
MAX_LIMIT = 500


class CallSummary(BaseModel):
    id: int
    call_id: str
    parent_call_id: str | None
    created_at: datetime
    channel: str
    method: str
    path: str
    tool: str
    status: int
    is_error: bool
    error: str | None
    duration_ms: int
    client_key: str | None
    client_name: str | None = None
    client_ip: str | None
    user_agent: str | None
    request_preview: str
    children: int = 0


class CallDetail(CallSummary):
    request_body: str
    response_body: str
    response_truncated: bool
    children_calls: list[CallSummary] = []


class CallList(BaseModel):
    calls: list[CallSummary]
    next_before: int | None


def summary(call: ApiCall, children: int = 0, names: dict[str, str] | None = None) -> CallSummary:
    return CallSummary(
        id=call.id,
        call_id=call.call_id,
        parent_call_id=call.parent_call_id,
        created_at=call.created_at,
        channel=call.channel,
        method=call.method,
        path=call.path,
        tool=call.tool,
        status=call.status,
        is_error=call.is_error,
        error=(call.error or "")[:PREVIEW_CHARS] or None,
        duration_ms=call.duration_ms,
        client_key=call.client_key,
        client_name=(names or {}).get(call.client_key or ""),
        client_ip=call.client_ip,
        user_agent=call.user_agent,
        request_preview=call.request_body[:PREVIEW_CHARS],
        children=children,
    )


def public_base(request: Request, configured: str) -> str:
    if configured:
        return configured.rstrip("/")
    return f"{request.url.scheme}://{request.url.netloc}"


def pretty(body: str) -> str:
    try:
        return json.dumps(json.loads(body), ensure_ascii=False, indent=2)
    except ValueError:
        return body


class CallFilters(BaseModel):
    q: str | None = None
    tool: str | None = None
    channel: str | None = None
    client_key: str | None = None
    errors: bool = False
    roots: bool = False
    before: int | None = None
    limit: int = DEFAULT_LIMIT


def _query(filters: CallFilters) -> Select[ApiCall]:
    statement = select(ApiCall).order_by(ApiCall.id.desc()).limit(min(filters.limit, MAX_LIMIT))
    if filters.q:
        pattern = f"%{filters.q}%"
        statement = statement.where(
            or_(
                ApiCall.path.ilike(pattern),
                ApiCall.request_body.ilike(pattern),
                ApiCall.response_body.ilike(pattern),
                ApiCall.error.ilike(pattern),
            )
        )
    if filters.tool:
        statement = statement.where(ApiCall.tool == filters.tool)
    if filters.channel:
        statement = statement.where(ApiCall.channel == filters.channel)
    if filters.client_key:
        statement = statement.where(ApiCall.client_key == filters.client_key)
    if filters.errors:
        statement = statement.where(ApiCall.is_error.is_(True))
    if filters.roots:
        statement = statement.where(ApiCall.parent_call_id.is_(None))
    if filters.before is not None:
        statement = statement.where(ApiCall.id < filters.before)
    return statement


class KeyRow(BaseModel):
    id: int
    name: str
    prefix: str
    created_at: datetime
    revoked_at: datetime | None
    calls: int
    last_used: datetime | None


def build_admin_router(
    database: Callable[[], Database],
    recorder: Callable[[], CallRecorder | None],
    keys: KeyStore,
    public_url: str = "",
) -> APIRouter:
    router = APIRouter(prefix="/admin", tags=["admin"])

    def render(request: Request, template: str, context: dict[str, Any]) -> HTMLResponse:
        response = TEMPLATES.TemplateResponse(request, template, context)
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        return response

    async def key_rows() -> list[KeyRow]:
        stored = await keys.all()
        async with database().session() as session:
            usage = await session.execute(
                select(ApiCall.client_key, func.count(), func.max(ApiCall.created_at))
                .where(ApiCall.parent_call_id.is_(None))
                .group_by(ApiCall.client_key)
            )
            used = {str(fp): (int(count), last) for fp, count, last in usage.all()}
        rows = []
        for k in stored:
            count, last = used.get(k.key_hash[:FINGERPRINT_CHARS], (0, None))
            rows.append(
                KeyRow(
                    id=k.id,
                    name=k.name,
                    prefix=k.prefix,
                    created_at=k.created_at,
                    revoked_at=k.revoked_at,
                    calls=count,
                    last_used=last,
                )
            )
        return rows

    @router.get("/keys", response_class=HTMLResponse)
    async def keys_page(request: Request) -> HTMLResponse:
        return render(request, "keys.html", {"keys": await key_rows(), "created": None})

    @router.post("/keys", response_class=HTMLResponse)
    async def create_key(
        request: Request, name: Annotated[str, Form(min_length=1, max_length=120)]
    ) -> HTMLResponse:
        key = await keys.create(name.strip())
        created = {
            "name": name.strip(),
            "key": key,
            "mcp_url": f"{public_base(request, public_url)}/mcp/{key}",
        }
        return render(request, "keys.html", {"keys": await key_rows(), "created": created})

    @router.post("/keys/{key_id}/revoke", response_class=HTMLResponse)
    async def revoke_key(request: Request, key_id: int) -> HTMLResponse:
        await keys.revoke(key_id)
        return render(request, "keys.html", {"keys": await key_rows(), "created": None})

    async def list_calls(filters: CallFilters) -> CallList:
        active = recorder()
        if active is not None:
            await active.flush()
        names = await keys.names_by_fingerprint()
        async with database().session() as session:
            calls = list((await session.execute(_query(filters))).scalars())
            ids = [c.call_id for c in calls]
            counts: dict[str, int] = {}
            if ids:
                rows = await session.execute(
                    select(ApiCall.parent_call_id, func.count())
                    .where(ApiCall.parent_call_id.in_(ids))
                    .group_by(ApiCall.parent_call_id)
                )
                counts = {str(parent): int(count) for parent, count in rows.all()}
        next_before = calls[-1].id if len(calls) == min(filters.limit, MAX_LIMIT) else None
        return CallList(
            calls=[summary(c, counts.get(c.call_id, 0), names) for c in calls], next_before=next_before
        )

    async def one_call(call_id: str) -> CallDetail:
        async with database().session() as session:
            call = (
                await session.execute(select(ApiCall).where(ApiCall.call_id == call_id))
            ).scalar_one_or_none()
            if call is None:
                raise HTTPException(status_code=404, detail="call not found")
            children = list(
                (
                    await session.execute(
                        select(ApiCall).where(ApiCall.parent_call_id == call_id).order_by(ApiCall.id)
                    )
                ).scalars()
            )
        names = await keys.names_by_fingerprint()
        base: dict[str, Any] = summary(call, len(children), names).model_dump()
        return CallDetail(
            **base,
            request_body=call.request_body,
            response_body=call.response_body,
            response_truncated=call.response_truncated,
            children_calls=[summary(c, 0, names) for c in children],
        )

    async def client_rows() -> list[ClientHealth]:
        return await clients_health(database(), await keys.names_by_fingerprint())

    @router.get("/api/clients", response_model=list[ClientHealth])
    async def api_clients() -> list[ClientHealth]:
        return await client_rows()

    @router.get("/clients", response_class=HTMLResponse)
    async def clients_page(request: Request) -> HTMLResponse:
        return render(request, "clients.html", {"clients": await client_rows()})

    @router.get("/api/calls", response_model=CallList)
    async def api_calls(filters: Annotated[CallFilters, Query()]) -> CallList:
        return await list_calls(filters)

    @router.get("/api/calls/{call_id}")
    async def api_call(call_id: str) -> dict[str, Any]:
        detail = await one_call(call_id)
        data = detail.model_dump(mode="json")
        data["children"] = data.pop("children_calls")
        return data

    @router.get("", response_class=HTMLResponse)
    async def page(request: Request, filters: Annotated[CallFilters, Query()]) -> HTMLResponse:
        listed = await list_calls(filters)
        older_url = None
        if listed.next_before is not None:
            params = {
                k: v for k, v in filters.model_dump(exclude={"before"}).items() if v not in (None, "", False)
            }
            older_url = "/admin?" + urlencode({**params, "before": listed.next_before})
        response = TEMPLATES.TemplateResponse(
            request, "calls.html", {"calls": listed.calls, "older_url": older_url, "f": filters}
        )
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        return response

    @router.get("/calls/{call_id}", response_class=HTMLResponse)
    async def call_page(request: Request, call_id: str) -> HTMLResponse:
        detail = await one_call(call_id)
        response = TEMPLATES.TemplateResponse(
            request,
            "call.html",
            {
                "call": detail,
                "request_text": pretty(detail.request_body),
                "response_text": pretty(detail.response_body),
            },
        )
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        return response

    return router
