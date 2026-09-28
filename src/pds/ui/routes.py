import html
import time
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from pds.domain import Intent
from pds.service.orchestrator import ProductService
from pds.service.schemas import ProductQuery

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src https://cdn.jsdelivr.net; style-src 'unsafe-inline'; "
    "img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)
AVAILABILITY_LABELS = {
    "in_stock": "в наявності",
    "out_of_stock": "немає",
    "preorder": "передзамовлення",
    "on_order": "під замовлення",
    "unknown": "невідомо",
}
VERDICT_LABELS = {"same": "та сама модель", "different": "інша модель", "unsure": "не впевнений"}


def _blank(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


def build_ui_router(products: ProductService) -> APIRouter:
    router = APIRouter(tags=["ui"])

    @router.get("/", response_class=HTMLResponse)
    async def search_page(request: Request) -> HTMLResponse:
        response = TEMPLATES.TemplateResponse(request, "page.html", {})
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        return response

    @router.get("/ui/search", response_class=HTMLResponse)
    async def search_results(
        request: Request,
        brand: Annotated[str | None, Query()] = None,
        model: Annotated[str | None, Query()] = None,
        query: Annotated[str | None, Query()] = None,
        intent: Annotated[Intent, Query()] = Intent.ALL,
        city: Annotated[str | None, Query()] = None,
        in_stock: Annotated[bool, Query()] = False,
        refresh: Annotated[bool, Query()] = False,
    ) -> HTMLResponse:
        context: dict[str, object] = {"availability": AVAILABILITY_LABELS}
        try:
            product_query = ProductQuery(
                brand=_blank(brand),
                model=_blank(model),
                query=_blank(query),
                intent=intent,
                city=_blank(city),
                in_stock=in_stock,
                refresh=refresh,
            )
        except ValidationError:
            context["error"] = "Вкажіть модель або вільний запит."
            return TEMPLATES.TemplateResponse(request, "results.html", context)
        started = time.monotonic()
        context["answer"] = await products.answer(product_query, "ui_search")
        context["elapsed"] = time.monotonic() - started
        return TEMPLATES.TemplateResponse(request, "results.html", context)

    @router.post("/ui/judgment/{judgment_id}", response_class=HTMLResponse)
    async def judgment(judgment_id: str, verdict: Annotated[str, Form()]) -> HTMLResponse:
        if verdict not in VERDICT_LABELS:
            return HTMLResponse('<p class="error">Невідомий вердикт.</p>')
        result = await products.submit_judgment(judgment_id, verdict, ["manual check in the web UI"])
        text = {
            "stored": "Збережено: дані сторінки додано. Повторіть пошук, щоб побачити оновлення.",
            "rejected": "Збережено: сторінку відкинуто.",
            "queued_for_review": "Збережено: пара пішла в чергу перевірки.",
            "needs_extraction": "Збережено: модель підтверджено, але сторінку ще треба розібрати агентом.",
            "already_resolved": "Це рішення вже ухвалено раніше.",
        }.get(result.status, result.detail)
        return HTMLResponse(
            f'<p class="meta">Ваше рішення: {VERDICT_LABELS[verdict]}. {html.escape(text)}</p>'
        )

    return router
