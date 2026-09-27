from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from pds.review.service import ReviewError, ReviewService

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def build_review_router(service: ReviewService) -> APIRouter:
    router = APIRouter(prefix="/review", tags=["review"])

    @router.get("", response_class=HTMLResponse)
    async def review_list(request: Request, status: str = "open") -> HTMLResponse:
        items = await service.list_items(status)
        return TEMPLATES.TemplateResponse(request, "list.html", {"items": items, "status": status})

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
