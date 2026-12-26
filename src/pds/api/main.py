import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

import httpx
import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from mcp.server.transport_security import TransportSecuritySettings

from pds.api.auth import ApiKeyMiddleware, inner_app, parse_keys
from pds.api.disconnect import ClientGone, while_connected
from pds.api.keys import KeyStore, fingerprint
from pds.calls.admin import build_admin_router
from pds.calls.clients import ServicesSummary, ServicesWatch
from pds.calls.recorder import CallRecorder
from pds.config import Settings, get_settings
from pds.db.session import Database
from pds.domain import Intent
from pds.mcp_server import ApiBackend, build_server
from pds.observability import configure_logging
from pds.places.models import PlacesAnswer, PlacesRequest
from pds.review.routes import build_review_router
from pds.service.batches import (
    BatchForbidden,
    BatchNotFound,
    BatchRequest,
    BatchResults,
    BatchService,
    BatchStatus,
)
from pds.service.container import Container, build_container
from pds.service.guides import GuidesAnswer, GuidesRequest
from pds.service.inspect import InspectAnswer, InspectRequest
from pds.service.listings import ListingsAnswer, ListingsQuery
from pds.service.pages import PageContent, PageRequest
from pds.service.schemas import (
    ExtractionSubmission,
    JudgmentSubmission,
    ProductAnswer,
    ProductQuery,
    SubmissionResult,
)
from pds.service.watches import (
    PriceChanges,
    PriceHistory,
    Watch,
    WatchList,
    WatchNotFound,
    WatchRequest,
    WatchService,
)
from pds.service.web_search import WebSearchAnswer, WebSearchRequest
from pds.ui.routes import build_ui_router


class ServiceHealth(ServicesSummary):
    batches_working: bool


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    state: dict[str, Container] = {}
    runners: dict[str, BatchService] = {}
    watchers: dict[str, WatchService] = {}
    services_watch = ServicesWatch()

    keys = parse_keys(settings.api_keys)
    mcp_server = build_server(
        ApiBackend(
            "http://pds.internal",
            client=httpx.AsyncClient(
                transport=httpx.ASGITransport(app=inner_app(lambda: app)),
                base_url="http://pds.internal",
                timeout=settings.request_timeout_s + 60,
            ),
            api_key=keys[0] if keys else None,
        )
    )
    mcp_app = mcp_server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        state["container"] = container or build_container(settings)
        app.include_router(build_review_router(state["container"].review))
        app.include_router(
            build_ui_router(
                state["container"].products, state["container"].listings, state["container"].pages
            )
        )
        batches = BatchService(state["container"].db, run, concurrency=settings.batch_concurrency)
        runners["batches"] = batches
        watches = WatchService(
            state["container"].db,
            run,
            state["container"].pages.open,
            settings.watch_concurrency,
            {fingerprint(key) for key in keys},
        )
        watchers["watches"] = watches
        background = [
            asyncio.create_task(batches.run_forever()),
            asyncio.create_task(watches.run_forever()),
        ]
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            for runner in background:
                runner.cancel()
            await asyncio.gather(*background, return_exceptions=True)
        if container is None:
            await state["container"].close()

    app = FastAPI(
        title="Product Data Search",
        version="0.1.0",
        description="Specs, offers and reviews for home appliances on the Ukrainian web, with provenance.",
        lifespan=lifespan,
    )
    app.router.routes.extend(mcp_app.routes)

    def database() -> Database | None:
        return state["container"].db if "container" in state else None

    key_store = KeyStore(database, keys)
    app.include_router(
        build_admin_router(
            lambda: services().db,
            lambda: getattr(app.state, "call_recorder", None),
            key_store,
            settings.public_url,
        )
    )
    if keys:
        app.add_middleware(ApiKeyMiddleware, keys=keys, store=key_store)
    app.add_middleware(
        CallRecorder,
        database=database,
        on_ready=lambda recorder: setattr(app.state, "call_recorder", recorder),
    )

    def services() -> Container:
        return state["container"]

    async def run(query: ProductQuery, intent: Intent | None, operation: str) -> ProductAnswer:
        if intent is not None:
            query = query.model_copy(update={"intent": intent})
        note: str | None = None
        if query.gtin and not query.model and not query.query:
            match = await services().barcodes.resolve(query.gtin)
            if match is None:
                note = f"no page carrying barcode {query.gtin} was found; pass brand and model instead"
            else:
                query = query.model_copy(update={"brand": match.brand, "model": match.model})
                note = f"model {match.model} taken from barcode {match.gtin} ({match.source})"
        answer = await services().products.answer(query, operation)
        if note is not None:
            answer.warnings.append(note)
        return answer

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/healthz/services", response_model=ServiceHealth)
    async def services_summary() -> ServiceHealth:
        summary = await services_watch.summary(services().db)
        return ServiceHealth(**summary.model_dump(), batches_working=batch_service().working)

    @app.post("/v1/search_product", response_model=ProductAnswer)
    async def search_product(query: ProductQuery) -> ProductAnswer:
        return await run(query, None, "search_product")

    @app.post("/v1/get_specs", response_model=ProductAnswer)
    async def get_specs(query: ProductQuery) -> ProductAnswer:
        return await run(query, Intent.SPECS, "get_specs")

    @app.post("/v1/find_offers", response_model=ProductAnswer)
    async def find_offers(query: ProductQuery) -> ProductAnswer:
        intent = Intent.USED if query.intent == Intent.USED else Intent.OFFERS
        return await run(query, intent, "find_offers")

    @app.post("/v1/get_reviews", response_model=ProductAnswer)
    async def get_reviews(query: ProductQuery) -> ProductAnswer:
        return await run(query, Intent.REVIEWS, "get_reviews")

    @app.get("/v1/search", response_model=ProductAnswer)
    async def search_text(q: str, refresh: bool = False) -> ProductAnswer:
        return await run(ProductQuery(query=q, refresh=refresh), None, "search_text")

    @app.get("/v1/search_listings", response_model=ListingsAnswer)
    async def search_listings(
        request: Request,
        q: str,
        used: bool = False,
        city: str | None = None,
        limit: int = 40,
        min_price: Decimal | None = None,
        max_price: Decimal | None = None,
        alternatives: Annotated[list[str] | None, Query()] = None,
        more_shops: bool = False,
    ) -> ListingsAnswer:
        query = ListingsQuery(
            query=q,
            used=used,
            city=city,
            limit=limit,
            min_price=min_price,
            max_price=max_price,
            alternatives=alternatives or [],
            more_shops=more_shops,
        )
        return await while_connected(request, services().listings.search(query))

    @app.post("/v1/research_guides", response_model=GuidesAnswer)
    async def research_guides(body: GuidesRequest) -> GuidesAnswer:
        return await services().guides.research(body)

    @app.post("/v1/inspect_products", response_model=InspectAnswer)
    async def inspect_products(body: InspectRequest, request: Request) -> InspectAnswer:
        return await while_connected(request, services().inspect.inspect(body))

    @app.post("/v1/fetch_page", response_model=PageContent)
    async def fetch_page(body: PageRequest) -> PageContent:
        return await services().pages.open(body)

    @app.post("/v1/places", response_model=PlacesAnswer)
    async def places(body: PlacesRequest, request: Request) -> PlacesAnswer:
        return await while_connected(request, services().places.search(body))

    @app.post("/v1/web_search", response_model=WebSearchAnswer)
    async def web_search(body: WebSearchRequest, request: Request) -> WebSearchAnswer:
        return await while_connected(request, services().web_search.search(body))

    @app.post("/v1/submit_judgment", response_model=SubmissionResult)
    async def submit_judgment(body: JudgmentSubmission) -> SubmissionResult:
        return await services().products.submit_judgment(body.judgment_id, body.verdict, body.evidence)

    @app.post("/v1/submit_extraction", response_model=SubmissionResult)
    async def submit_extraction(body: ExtractionSubmission) -> SubmissionResult:
        return await services().products.submit_extraction(body.extraction_id, body.data)

    @app.get("/v1/metrics/fetch")
    async def fetch_metrics() -> dict[str, dict[str, dict[str, int]]]:
        return await services().metrics.snapshot()

    def batch_service() -> BatchService:
        return runners["batches"]

    def caller(request: Request) -> tuple[str | None, bool]:
        return getattr(request.state, "client_key", None), getattr(request.state, "role", "admin") == "admin"

    @app.post("/v1/batches", response_model=BatchStatus, status_code=202)
    async def create_batch(body: BatchRequest, request: Request) -> BatchStatus:
        return await batch_service().create(body, caller(request)[0])

    @app.get("/v1/batches/{batch_id}", response_model=BatchStatus)
    async def batch_status(batch_id: uuid.UUID, request: Request) -> BatchStatus:
        key, admin = caller(request)
        return await batch_service().status(batch_id, key, admin)

    @app.get("/v1/batches/{batch_id}/results", response_model=BatchResults)
    async def batch_results(
        batch_id: uuid.UUID, request: Request, offset: int = 0, limit: int = 50
    ) -> BatchResults:
        key, admin = caller(request)
        return await batch_service().results(batch_id, key, admin, offset, limit)

    def owner(request: Request) -> str:
        return caller(request)[0] or ""

    @app.post("/v1/price_watches", response_model=list[Watch], status_code=201)
    async def watch_prices(body: WatchRequest, request: Request) -> list[Watch]:
        return await watchers["watches"].create(body, owner(request))

    @app.get("/v1/price_watches", response_model=WatchList)
    async def price_watches(
        request: Request, offset: int = 0, limit: int = 50, everyone: bool = False
    ) -> WatchList:
        whose = None if everyone and caller(request)[1] else owner(request)
        return await watchers["watches"].list_all(whose, max(offset, 0), limit)

    @app.get("/v1/price_watches/{watch_id}", response_model=PriceHistory)
    async def price_history(watch_id: uuid.UUID, request: Request) -> PriceHistory:
        return await watchers["watches"].history(watch_id, owner(request))

    @app.delete("/v1/price_watches/{watch_id}", status_code=204)
    async def stop_watching(watch_id: uuid.UUID, request: Request) -> None:
        await watchers["watches"].stop(watch_id, None if caller(request)[1] else owner(request))

    @app.get("/v1/price_changes", response_model=PriceChanges)
    async def price_changes(
        request: Request,
        days: Annotated[int, Query(ge=1, le=365)] = 7,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: int = 50,
    ) -> PriceChanges:
        since = datetime.now(UTC) - timedelta(days=days)
        return await watchers["watches"].changes(owner(request), since, offset, limit)

    @app.exception_handler(WatchNotFound)
    async def watch_not_found(request: Request, exc: WatchNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "price watch not found"})

    @app.exception_handler(BatchNotFound)
    async def batch_not_found(request: Request, exc: BatchNotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "batch not found"})

    @app.exception_handler(BatchForbidden)
    async def batch_forbidden(request: Request, exc: BatchForbidden) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": "batch not found"})

    @app.exception_handler(ClientGone)
    async def client_gone(request: Request, exc: ClientGone) -> JSONResponse:
        return JSONResponse(status_code=499, content={"detail": "the client closed the connection"})

    @app.exception_handler(ValueError)
    async def value_error(request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    return app


def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    uvicorn.run(
        create_app(settings),
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        access_log=False,
    )
