import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import Select, func, or_, select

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


def summary(call: ApiCall, children: int = 0) -> CallSummary:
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
        client_ip=call.client_ip,
        user_agent=call.user_agent,
        request_preview=call.request_body[:PREVIEW_CHARS],
        children=children,
    )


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


def build_admin_router(
    database: Callable[[], Database], recorder: Callable[[], CallRecorder | None]
) -> APIRouter:
    router = APIRouter(prefix="/admin", tags=["admin"])

    async def list_calls(filters: CallFilters) -> CallList:
        active = recorder()
        if active is not None:
            await active.flush()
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
        return CallList(calls=[summary(c, counts.get(c.call_id, 0)) for c in calls], next_before=next_before)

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
        base: dict[str, Any] = summary(call, len(children)).model_dump()
        return CallDetail(
            **base,
            request_body=call.request_body,
            response_body=call.response_body,
            response_truncated=call.response_truncated,
            children_calls=[summary(c) for c in children],
        )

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
