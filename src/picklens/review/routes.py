from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from picklens.review.service import ReviewError, ReviewService

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src https://cdn.jsdelivr.net; style-src 'unsafe-inline'; "
    "img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)


def build_review_router(service: ReviewService) -> APIRouter:
    router = APIRouter(prefix="/review", tags=["review"])

    @router.get("", response_class=HTMLResponse)
    async def review_list(request: Request, status: str = "open") -> HTMLResponse:
        items = await service.list_items(status)
        response = TEMPLATES.TemplateResponse(request, "list.html", {"items": items, "status": status})
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        return response

    @router.post("/{item_id}/decide", response_class=HTMLResponse)
    async def review_decide(request: Request, item_id: int, choice: Annotated[str, Form()]) -> HTMLResponse:
        error = None
        try:
            await service.decide(item_id, choice)
        except ReviewError as exc:
            error = str(exc)
        item, product = await service.get(item_id)
        return TEMPLATES.TemplateResponse(
            request,
            "item.html",
            {"item": item, "product": product, "error": error},
        )

    return router
