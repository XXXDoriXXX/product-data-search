import html
import re
import time
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from picklens.domain import Intent
from picklens.fetch.guard import UnsafeUrl
from picklens.service.listings import ListingSearchService, ListingsQuery
from picklens.service.orchestrator import ProductService
from picklens.service.pages import PageRequest, PageService
from picklens.service.schemas import ProductQuery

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
UNIT_LABELS = {
    "l": "л",
    "kg": "кг",
    "cm": "см",
    "dB": "дБ",
    "W": "Вт",
    "kWh": "кВт·год",
    "rpm": "об/хв",
    "pcs": "шт",
    "h": "год",
    "month": "міс",
    "year": "р.",
}
KEY_LABELS = {
    "volume_total": "Загальний об'єм",
    "volume_net": "Корисний об'єм",
    "fridge_volume": "Об'єм холодильної камери",
    "freezer_volume": "Об'єм морозильної камери",
    "height": "Висота",
    "width": "Ширина",
    "depth": "Глибина",
    "weight": "Вага",
    "energy_class": "Клас енергоспоживання",
    "energy_class_legacy": "Клас енергоспоживання (стара шкала)",
    "annual_energy": "Річне споживання енергії",
    "noise_level": "Рівень шуму",
    "spin_noise_level": "Рівень шуму при віджимі",
    "max_load": "Максимальне завантаження",
    "dryer_load": "Завантаження для сушіння",
    "spin_speed": "Швидкість віджиму",
    "place_settings": "Комплектів посуду",
    "programs_count": "Кількість програм",
    "water_consumption": "Витрата води",
    "no_frost": "Система No Frost",
    "freezing_capacity": "Потужність заморожування",
    "power": "Потужність",
}
DISPLAY_VALUES = {"yes": "так", "no": "ні", "●": "так", "✓": "так", "✔": "так", "no_frost": "No Frost"}
WARNING_LABELS = {
    "model code not recognized; pass brand and model explicitly": "Не вдалося розпізнати код моделі.",
    "refresh hit the request time limit; data may be incomplete": (
        "Пошук у мережі не вклався в ліміт часу, дані можуть бути неповними. Спробуйте повторити запит."
    ),
    "no verified data found for this model": "Для цієї моделі не знайдено перевірених даних.",
}
MODEL_NOT_RECOGNIZED = "model code not recognized; pass brand and model explicitly"
VERDICT_LABELS = {"same": "та сама модель", "different": "інша модель", "unsure": "не впевнений"}


def spec_label(key: str, label: str) -> str:
    return KEY_LABELS.get(key, label)


def spec_value(value: str, unit: str | None, value_num: float | None) -> str:
    shown = DISPLAY_VALUES.get(value.strip(), value)
    if unit and value_num is not None:
        return f"{shown} {UNIT_LABELS.get(unit, unit)}"
    return shown


def warning_text(warning: str) -> str:
    return WARNING_LABELS.get(warning, warning)


TEMPLATES.env.globals.update(
    spec_label=spec_label,
    spec_value=spec_value,
    warning_text=warning_text,
    MODEL_NOT_RECOGNIZED=MODEL_NOT_RECOGNIZED,
)


def _blank(value: str | None) -> str | None:
    return value.strip() if value and value.strip() else None


def _amount(value: str | None) -> Decimal | None:
    digits = re.sub(r"[^\d]", "", value or "")
    return Decimal(digits) if digits else None


def build_ui_router(
    products: ProductService, listings: ListingSearchService, pages: PageService
) -> APIRouter:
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
        mode: Annotated[str, Query()] = "model",
        min_price: Annotated[str | None, Query()] = None,
        max_price: Annotated[str | None, Query()] = None,
    ) -> HTMLResponse:
        context: dict[str, object] = {"availability": AVAILABILITY_LABELS}
        if mode == "any":
            text = _blank(query) or " ".join(filter(None, [_blank(brand), _blank(model)]))
            if len(text) < 2:
                context["error"] = "Опишіть товар словами, наприклад «крісло офісне»."
                return TEMPLATES.TemplateResponse(request, "results.html", context)
            started = time.monotonic()
            context["listings"] = await listings.search(
                ListingsQuery(
                    query=text,
                    used=intent == Intent.USED,
                    city=_blank(city),
                    min_price=_amount(min_price),
                    max_price=_amount(max_price),
                )
            )
            context["elapsed"] = time.monotonic() - started
            return TEMPLATES.TemplateResponse(request, "listings.html", context)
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

    @router.get("/ui/page", response_class=HTMLResponse)
    async def page_view(request: Request, url: Annotated[str, Query()]) -> HTMLResponse:
        started = time.monotonic()
        context: dict[str, object] = {"availability": AVAILABILITY_LABELS}
        try:
            context["page"] = await pages.open(PageRequest(url=url, max_chars=20000))
        except UnsafeUrl as exc:
            context["error"] = f"Цю адресу відкрити не можна: {exc}"
        context["elapsed"] = time.monotonic() - started
        response = TEMPLATES.TemplateResponse(request, "page_view.html", context)
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        return response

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
