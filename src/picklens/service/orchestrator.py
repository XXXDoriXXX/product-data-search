import asyncio
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from picklens.config import Settings
from picklens.db.models import Offer, Product, RequestLog, ResolvedAttribute
from picklens.db.session import Database
from picklens.domain import (
    Availability,
    ExtractedRecord,
    FetchResult,
    Intent,
    OfferData,
    SourceType,
    SpecItem,
    Verdict,
)
from picklens.extract.attributes import AttributeCatalog
from picklens.extract.generic import EXTRACTION_SCHEMA, extraction_task, is_sufficient, record_from_payload
from picklens.extract.values import availability_from, currency_from, parse_price
from picklens.fetch.base import FetchClient
from picklens.identity.gtin import normalize_gtins
from picklens.identity.matcher import CandidateEvidence, IdentityDecision, confirm_with_gtins, decide_identity
from picklens.identity.normalizer import ModelId, compact, normalize_model
from picklens.kb.repository import KnowledgeBase, ProductData
from picklens.llm.base import IdentityQuestion, LLMProvider
from picklens.observability import get_logger, record_cost, request_scope
from picklens.query.parser import parse_query
from picklens.resolve.service import ResolutionService
from picklens.resolve.trust import TrustPriors
from picklens.search.discovery import Candidate, DiscoveryService
from picklens.service.judgments import JudgmentStore, to_request
from picklens.service.schemas import (
    Freshness,
    OfferOut,
    ProductAnswer,
    ProductOut,
    ProductQuery,
    ReviewOut,
    SourceRef,
    SpecOut,
    SubmissionResult,
)
from picklens.sites.registry import AdapterRegistry

log = get_logger(__name__)
_requested_gtins: ContextVar[frozenset[str]] = ContextVar("requested_gtins", default=frozenset())

WANTS: dict[Intent, tuple[bool, bool, bool]] = {
    Intent.SPECS: (True, False, False),
    Intent.OFFERS: (False, True, False),
    Intent.REVIEWS: (False, False, True),
    Intent.USED: (False, True, False),
    Intent.ALL: (True, True, True),
}
OFFER_CONFIDENCE = {Verdict.SAME.value: 0.95, Verdict.SAME_VARIANT.value: 0.85, "agent_same": 0.9}
GTIN_TRUST_FLOOR = 0.7
HTML_RE = re.compile(r"^\s*(<!doctype|<html)", re.I)


@dataclass
class Understood:
    model: ModelId | None
    intent: Intent
    city: str | None
    in_stock: bool


@dataclass
class Wants:
    specs: bool
    offers: bool
    reviews: bool


def understand(query: ProductQuery) -> Understood:
    if query.model:
        parsed = parse_query(query.query) if query.query else None
        explicit = normalize_model(query.model, query.brand or (parsed.brand if parsed else None))
        return Understood(explicit if explicit.core else None, query.intent, query.city, query.in_stock)
    parsed = parse_query(query.query or "")
    model: ModelId | None = parsed.model
    if model is not None and query.brand:
        model = normalize_model(model.raw, query.brand)
    intent = query.intent if query.intent != Intent.ALL else parsed.intent
    return Understood(model, intent, query.city or parsed.city, query.in_stock or parsed.in_stock)


def evidence_for(record: ExtractedRecord, catalog: AttributeCatalog) -> CandidateEvidence:
    structured = list(record.model_strings)
    gtins = list(record.gtins)
    for spec in record.specs:
        attribute = catalog.match_key(spec.label)
        if attribute is None:
            continue
        if attribute.key == "model":
            structured.append(spec.value)
        elif attribute.key == "gtin":
            gtins.extend(re.findall(r"\d{8,14}", spec.value))
    page_text = record.page_text or " ".join(f"{s.label}: {s.value}" for s in record.specs)
    return CandidateEvidence(
        url=record.url,
        brand=record.brand,
        structured_models=structured,
        gtins=gtins,
        title=record.title,
        breadcrumbs=record.breadcrumbs,
        page_text=page_text,
    )


def record_from_feed(candidate: Candidate) -> ExtractedRecord:
    payload = candidate.payload or {}
    params: dict[str, str] = payload.get("params") or {}
    return ExtractedRecord(
        url=candidate.url,
        domain=candidate.domain,
        extractor="feed",
        title=payload.get("name") or candidate.title,
        brand=payload.get("vendor"),
        model_strings=[s for s in (payload.get("model"), payload.get("vendor_code")) if s],
        gtins=payload.get("barcodes") or [],
        specs=[SpecItem(label=k, value=v, snippet=f"{k}: {v}") for k, v in params.items() if k and v],
        offers=[
            OfferData(
                price=parse_price(payload.get("price")),
                currency=currency_from(payload.get("currency")),
                availability=availability_from(payload.get("available")),
                shop=candidate.domain,
                url=candidate.url,
                snippet=f"feed price={payload.get('price')} available={payload.get('available')}",
            )
        ],
        description=payload.get("description"),
        page_text=" ".join(
            filter(None, [payload.get("name"), payload.get("model"), payload.get("vendor_code")])
        ),
    )


def _grounded(value: str, page: str) -> bool:
    digits = re.findall(r"\d+(?:[.,]\d+)?", value)
    if digits:
        return all(d.replace(",", ".") in page or d in page for d in digits)
    return compact(value)[:40] in page


def ground_to_page(record: ExtractedRecord, markdown: str) -> ExtractedRecord:
    page_compact = compact(markdown)
    page_numbers = markdown.replace(" ", " ")
    grounded = record.model_copy(deep=True)
    grounded.specs = [
        s for s in record.specs if _grounded(s.value, page_numbers) or compact(s.value) in page_compact
    ]
    grounded.offers = [
        o
        for o in record.offers
        if o.price is None or compact(str(int(o.price))) in compact(page_numbers.replace(" ", ""))
    ]
    grounded.reviews = [r for r in record.reviews if compact(r.text)[:60] in page_compact]
    return grounded


class ProductService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        fetch: FetchClient,
        discovery: DiscoveryService,
        adapters: AdapterRegistry,
        kb: KnowledgeBase,
        resolution: ResolutionService,
        judgments: JudgmentStore,
        llm: LLMProvider,
        trust: TrustPriors,
        catalog: AttributeCatalog,
    ) -> None:
        self._settings = settings
        self._db = db
        self._fetch = fetch
        self._discovery = discovery
        self._adapters = adapters
        self._kb = kb
        self._resolution = resolution
        self._judgments = judgments
        self._llm = llm
        self._trust = trust
        self._catalog = catalog
        self._semaphore = asyncio.Semaphore(settings.fetch_concurrency)
        self._product_locks: dict[str, asyncio.Lock] = {}

    def _is_stale(self, product: Product, wants: Wants, in_stock: bool) -> bool:
        now = datetime.now(UTC)
        offers_ttl = self._settings.in_stock_offers_ttl_hours if in_stock else self._settings.offers_ttl_hours
        checks = [
            (wants.specs, product.specs_refreshed_at, self._settings.specs_ttl_hours),
            (wants.offers, product.offers_refreshed_at, offers_ttl),
            (wants.reviews, product.reviews_refreshed_at, self._settings.reviews_ttl_hours),
        ]
        return any(
            wanted and (refreshed is None or now - refreshed > timedelta(hours=ttl))
            for wanted, refreshed, ttl in checks
        )

    async def answer(self, query: ProductQuery, operation: str = "search_product") -> ProductAnswer:
        requested = frozenset({query.gtin.strip()}) if query.gtin and query.gtin.strip() else frozenset()
        token = _requested_gtins.set(requested)
        try:
            return await self._answer(query, operation)
        finally:
            _requested_gtins.reset(token)

    async def _answer(self, query: ProductQuery, operation: str) -> ProductAnswer:
        started = time.monotonic()
        with request_scope() as (trace_id, ledger):
            understood = understand(query)
            wants = Wants(*WANTS[understood.intent])
            warnings: list[str] = []
            product: Product | None = None
            served_from_cache = True
            if understood.model is None:
                warnings.append("model code not recognized; pass brand and model explicitly")
            else:
                product = await self._kb.lookup(understood.model)
                if product is None or query.refresh or self._is_stale(product, wants, understood.in_stock):
                    served_from_cache = False
                    product = product or await self._kb.get_or_create(understood.model)
                    lock = self._product_locks.setdefault(product.canonical_id, asyncio.Lock())
                    async with lock:
                        try:
                            await asyncio.wait_for(
                                self._refresh(product, understood, wants), self._settings.request_timeout_s
                            )
                        except TimeoutError:
                            warnings.append("refresh hit the request time limit; data may be incomplete")
            answer = await self._build_answer(
                query, understood, wants, product, served_from_cache, trace_id, warnings
            )
            answer.total_cost_usd = float(ledger.total)
            answer.cost_breakdown = ledger.breakdown()
            await self._log(
                trace_id, operation, query, served_from_cache, started, ledger.total, answer.cost_breakdown
            )
        return answer

    async def _refresh(self, product: Product, understood: Understood, wants: Wants) -> None:
        model = understood.model
        if model is None:
            return
        discovery = await self._discovery.discover(model, understood.intent)
        tasks = [self._process(candidate, product, model, wants) for candidate in discovery.candidates]
        await asyncio.gather(*tasks)
        await self._resolution.resolve_product(product.id)
        await self._kb.mark_refreshed(product.id, wants.specs, wants.offers, wants.reviews)

    async def _process(self, candidate: Candidate, product: Product, model: ModelId, wants: Wants) -> None:
        async with self._semaphore:
            try:
                await self._process_candidate(candidate, product, model, wants)
            except Exception:
                log.exception("candidate_failed", url=candidate.url)

    async def _process_candidate(
        self, candidate: Candidate, product: Product, model: ModelId, wants: Wants
    ) -> None:
        if candidate.payload:
            await self._verify_and_store(
                product, model, record_from_feed(candidate), None, candidate.source_type
            )
            return
        adapter = self._adapters.for_url(candidate.url)
        if not adapter.is_product_url(candidate.url):
            return
        page = await self._fetch.fetch(adapter.product_request(candidate.url))
        record_cost(f"fetch:{candidate.domain}", page.cost_usd)
        if not page.ok:
            log.info("candidate_fetch_failed", url=candidate.url, status=page.status, error=page.error)
            return
        record: ExtractedRecord | None = await adapter.extract(candidate.url, page, self._fetch)
        if not is_sufficient(record, wants.specs, wants.offers) and HTML_RE.match(page.body):
            task = extraction_task(candidate.url, page.body)
            if self._llm.decides_on_server:
                data = await self._llm.extract(task["page_markdown"], EXTRACTION_SCHEMA)
                if data:
                    try:
                        llm_record = record_from_payload(
                            candidate.url, data, f"llm:{self._llm.name}", page_text=task["page_markdown"]
                        )
                    except ValueError as exc:
                        log.warning("llm_extraction_invalid", url=candidate.url, error=str(exc))
                    else:
                        record = ground_to_page(llm_record, task["page_markdown"])
            elif record is None or not (record.specs or record.offers):
                extraction_payload = {
                    "query": _query_view(model),
                    "product_id": product.id,
                    "url": candidate.url,
                    "domain": candidate.domain,
                    "source_type": candidate.source_type.value,
                    "page_markdown": task["page_markdown"],
                    "fetched_at": page.fetched_at.isoformat(),
                    "http_status": page.status,
                    "fetch_level": page.level,
                }
                probe = record or ExtractedRecord(
                    url=candidate.url,
                    domain=candidate.domain,
                    extractor="html_title",
                    title=candidate.title,
                    page_text=task["page_markdown"],
                )
                precheck = await self._decide(product, model, probe)
                if precheck.verdict == Verdict.NEEDS_JUDGMENT:
                    await self._open_identity_task(
                        product, model, probe, precheck, page, candidate.source_type, extraction_payload
                    )
                elif precheck.accepted:
                    await self._judgments.open_task(
                        "extraction", model.canonical_id, candidate.url, extraction_payload
                    )
                else:
                    await self._store(product, probe, precheck, page, candidate.source_type)
                return
        if record is None:
            return
        await self._verify_and_store(product, model, record, page, candidate.source_type)

    async def _decide(self, product: Product, model: ModelId, record: ExtractedRecord) -> IdentityDecision:
        decision = decide_identity(model, evidence_for(record, self._catalog), set(product.gtins))
        decision = confirm_with_gtins(decision, record.gtins, set(_requested_gtins.get()))
        if decision.verdict != Verdict.NEEDS_JUDGMENT:
            return decision
        cached = await self._judgments.cached_verdict(model.canonical_id, record.url)
        if cached is not None:
            return _from_judgment(cached.verdict, [*decision.evidence, *cached.evidence], cached.decided_by)
        if self._llm.decides_on_server:
            answer = await self._llm.judge_identity(_question(model, record, decision))
            if answer is not None:
                await self._judgments.record_verdict(
                    model.canonical_id, record.url, answer.verdict, answer.evidence, f"llm:{self._llm.name}"
                )
                if answer.verdict == Verdict.UNSURE:
                    await self._judgments.queue_identity_review(
                        product.id, record.url, _review_payload(model, record, decision)
                    )
                return _from_judgment(answer.verdict.value, answer.evidence, f"llm:{self._llm.name}")
        return decision

    async def _verify_and_store(
        self,
        product: Product,
        model: ModelId,
        record: ExtractedRecord,
        page: FetchResult | None,
        source_type: SourceType,
    ) -> IdentityDecision:
        decision = await self._decide(product, model, record)
        if decision.verdict == Verdict.NEEDS_JUDGMENT:
            await self._open_identity_task(product, model, record, decision, page, source_type, None)
            return decision
        await self._store(product, record, decision, page, source_type)
        return decision

    async def _open_identity_task(
        self,
        product: Product,
        model: ModelId,
        record: ExtractedRecord,
        decision: IdentityDecision,
        page: FetchResult | None,
        source_type: SourceType,
        extraction: dict[str, Any] | None,
    ) -> None:
        await self._judgments.open_task(
            "identity",
            model.canonical_id,
            record.url,
            {
                "query": _query_view(model),
                "product_id": product.id,
                "candidate": _candidate_view(record),
                "evidence": decision.evidence,
                "rule": decision.rule,
                "record": record.model_dump(mode="json"),
                "source_type": source_type.value,
                "fetched_at": (page.fetched_at if page else datetime.now(UTC)).isoformat(),
                "http_status": page.status if page else None,
                "fetch_level": page.level if page else None,
                "extraction": extraction,
            },
        )

    async def _store(
        self,
        product: Product,
        record: ExtractedRecord,
        decision: IdentityDecision,
        page: FetchResult | None,
        source_type: SourceType,
        fetched_at: datetime | None = None,
    ) -> SubmissionResult:
        fetched = fetched_at or (page.fetched_at if page else datetime.now(UTC))
        page_id = await self._kb.upsert_page(
            url=record.url,
            domain=record.domain,
            source_type=source_type,
            title=record.title,
            fetched_at=fetched,
            http_status=page.status if page else None,
            fetch_level=page.level if page else None,
            body=page.body if page else record.model_dump_json(),
            description=record.description,
            decision=decision,
            product_id=product.id if decision.accepted else None,
        )
        if not decision.accepted:
            return SubmissionResult(status="rejected", detail=decision.rule, product=product.canonical_id)
        counts = await self._kb.store_record(
            product.id,
            page_id,
            record,
            decision,
            fetched,
            store_specs=self._trust.usable_for_specs(record.domain),
        )
        gtins = normalize_gtins(record.gtins) if decision.verdict == Verdict.SAME else set()
        if gtins and self._trust.prior(record.domain) < GTIN_TRUST_FLOOR:
            gtins = set()
        category = record.breadcrumbs[-2] if len(record.breadcrumbs) >= 2 else None
        await self._kb.enrich_product(product.id, record.title, gtins, category)
        return SubmissionResult(
            status="stored",
            detail=decision.rule,
            product=product.canonical_id,
            facts_stored=counts.facts,
            offers_stored=counts.offers,
            reviews_stored=counts.reviews,
        )

    async def submit_judgment(self, judgment_id: str, verdict: str, evidence: list[str]) -> SubmissionResult:
        task = await self._judgments.get_task(judgment_id)
        if task is None or task.kind != "identity":
            return SubmissionResult(status="not_found", detail="no open identity judgment with this id")
        if task.status != "open":
            return SubmissionResult(status="already_resolved", detail=f"judgment is {task.status}")
        payload = task.payload
        product = await self._product(int(payload["product_id"]))
        record = ExtractedRecord.model_validate(payload["record"])
        verdict_value = Verdict(verdict)
        await self._judgments.record_verdict(
            task.query_canonical, task.candidate_key, verdict_value, evidence, "agent"
        )
        await self._judgments.close_task(task.id, verdict_value.value)
        if verdict_value == Verdict.UNSURE:
            await self._judgments.queue_identity_review(
                product.id,
                task.candidate_key,
                {
                    "query_canonical": task.query_canonical,
                    "query_model": payload["query"]["model"],
                    "candidate": payload["candidate"],
                    "evidence": [*payload.get("evidence", []), *evidence],
                },
            )
            return SubmissionResult(
                status="queued_for_review", detail="sent to human review", product=product.canonical_id
            )
        decision = _from_judgment(verdict_value.value, evidence, "agent")
        extraction = payload.get("extraction")
        if extraction and decision.accepted:
            await self._judgments.open_task(
                "extraction", task.query_canonical, task.candidate_key, extraction
            )
            return SubmissionResult(
                status="needs_extraction",
                detail="identity confirmed; the page has no structured data, call the product tool again "
                "to receive the extraction request",
                product=product.canonical_id,
            )
        result = await self._store(
            product,
            record,
            decision,
            None,
            SourceType(payload.get("source_type", SourceType.SMALL_SHOP.value)),
            fetched_at=datetime.fromisoformat(payload["fetched_at"]),
        )
        if decision.accepted:
            await self._resolution.resolve_product(product.id)
        return result

    async def submit_extraction(self, extraction_id: str, data: dict[str, Any]) -> SubmissionResult:
        task = await self._judgments.get_task(extraction_id)
        if task is None or task.kind != "extraction":
            return SubmissionResult(status="not_found", detail="no open extraction request with this id")
        if task.status != "open":
            return SubmissionResult(status="already_resolved", detail=f"extraction is {task.status}")
        payload = task.payload
        try:
            record = record_from_payload(payload["url"], data, "agent", page_text=payload["page_markdown"])
        except ValueError as exc:
            return SubmissionResult(status="invalid", detail=str(exc))
        record = ground_to_page(record, payload["page_markdown"])
        await self._judgments.close_task(task.id, "submitted")
        product = await self._product(int(payload["product_id"]))
        model = normalize_model(payload["query"]["model"], payload["query"]["brand"])
        page = FetchResult(
            url=payload["url"],
            final_url=payload["url"],
            status=payload.get("http_status") or 200,
            body=payload["page_markdown"],
            level=payload.get("fetch_level") or 0,
            fetched_at=datetime.fromisoformat(payload["fetched_at"]),
        )
        decision = await self._verify_and_store(
            product, model, record, page, SourceType(payload.get("source_type", SourceType.SMALL_SHOP.value))
        )
        if decision.verdict == Verdict.NEEDS_JUDGMENT:
            return SubmissionResult(
                status="queued_for_review",
                detail="identity needs a judgment; call the product tool again to receive it",
                product=product.canonical_id,
            )
        if not decision.accepted:
            return SubmissionResult(status="rejected", detail=decision.rule, product=product.canonical_id)
        await self._resolution.resolve_product(product.id)
        return SubmissionResult(
            status="stored",
            detail=f"{decision.rule}; {len(record.specs)} specs kept after grounding",
            product=product.canonical_id,
            facts_stored=len(record.specs),
            offers_stored=len(record.offers),
            reviews_stored=len(record.reviews),
        )

    async def _product(self, product_id: int) -> Product:
        return (await self._kb.load(product_id, review_limit=0)).product

    async def _build_answer(
        self,
        query: ProductQuery,
        understood: Understood,
        wants: Wants,
        product: Product | None,
        served_from_cache: bool,
        trace_id: str,
        warnings: list[str],
    ) -> ProductAnswer:
        if product is None:
            return ProductAnswer(
                query=query,
                product=None,
                confidence=0.0,
                freshness=Freshness(served_from_cache=served_from_cache),
                total_cost_usd=0.0,
                trace_id=trace_id,
                warnings=warnings,
            )
        data = await self._kb.load(product.id)
        specs = (
            [_spec(a) for a in data.attributes if a.status in ("resolved", "disputed")] if wants.specs else []
        )
        offers = self._offers(data, understood) if wants.offers else []
        reviews = (
            [
                ReviewOut(
                    text=r.text,
                    rating=r.rating,
                    best_rating=r.best_rating,
                    date=r.published_at,
                    source_url=r.source_url,
                    domain=r.domain,
                    fetched_at=r.fetched_at,
                    confidence=0.9,
                )
                for r in data.reviews
            ]
            if wants.reviews
            else []
        )
        pending = [to_request(t) for t in await self._judgments.open_tasks(product.canonical_id)]
        resolved = [s for s in specs if s.status == "resolved"]
        disputed = [s for s in specs if s.status == "disputed"]
        sources = _collect_sources(resolved, offers, reviews)
        fetched = [s.fetched_at for s in sources if isinstance(s.fetched_at, datetime)]
        if resolved:
            confidence = sum(s.confidence for s in resolved) / len(resolved)
        elif offers:
            confidence = max(o.confidence for o in offers)
        elif reviews:
            confidence = 0.9
        else:
            confidence = 0.0
        if not (resolved or offers or reviews) and not pending:
            warnings.append("no verified data found for this model")
        return ProductAnswer(
            query=query,
            product=ProductOut(
                canonical_id=data.product.canonical_id,
                brand=data.product.brand,
                model=data.product.model_core,
                display_model=data.product.display_model,
                title=data.product.title,
                gtins=list(data.product.gtins),
            ),
            confidence=round(confidence, 4),
            specs=resolved,
            disputed_specs=disputed,
            offers=offers,
            reviews=reviews,
            needs_judgment=pending,
            sources=sources,
            fetched_at=max(fetched) if fetched else None,
            freshness=Freshness(
                served_from_cache=served_from_cache,
                specs_refreshed_at=data.product.specs_refreshed_at,
                offers_refreshed_at=data.product.offers_refreshed_at,
                reviews_refreshed_at=data.product.reviews_refreshed_at,
            ),
            total_cost_usd=0.0,
            trace_id=trace_id,
            warnings=warnings,
        )

    def _offers(self, data: ProductData, understood: Understood) -> list[OfferOut]:
        latest: dict[tuple[str, str], Offer] = {}
        for offer in data.offers:
            key = (offer.url, offer.shop)
            current = latest.get(key)
            if current is None or offer.checked_at > current.checked_at:
                latest[key] = offer
        selected = []
        for offer in latest.values():
            if understood.intent == Intent.USED and offer.condition != "used":
                continue
            if understood.intent == Intent.OFFERS and offer.condition == "used":
                continue
            if understood.in_stock and offer.availability != Availability.IN_STOCK.value:
                continue
            if understood.city and offer.city and understood.city.lower() not in offer.city.lower():
                continue
            selected.append(offer)
        selected.sort(
            key=lambda o: (
                o.availability != Availability.IN_STOCK.value,
                o.price if o.price is not None else Decimal("Infinity"),
            )
        )
        return [
            OfferOut(
                shop=o.shop,
                domain=o.domain,
                url=o.url,
                price=o.price,
                currency=o.currency,
                availability=o.availability,
                condition=o.condition,
                city=o.city,
                checked_at=o.checked_at,
                identity=o.identity_verdict,
                confidence=OFFER_CONFIDENCE.get(o.identity_verdict, 0.8),
                extractor=o.extractor,
                sources=[
                    SourceRef(url=o.url, domain=o.domain, fetched_at=o.checked_at, extractor=o.extractor)
                ],
            )
            for o in selected
        ]

    async def _log(
        self,
        trace_id: str,
        operation: str,
        query: ProductQuery,
        served_from_cache: bool,
        started: float,
        cost: Decimal,
        breakdown: dict[str, float],
    ) -> None:
        latency_ms = int((time.monotonic() - started) * 1000)
        async with self._db.session() as session:
            session.add(
                RequestLog(
                    trace_id=trace_id,
                    operation=operation,
                    query=query.model_dump_json(),
                    served_from_cache=served_from_cache,
                    latency_ms=latency_ms,
                    cost_usd=cost,
                    cost_breakdown=breakdown,
                )
            )
        log.info(
            "request_done",
            operation=operation,
            served_from_cache=served_from_cache,
            latency_ms=latency_ms,
            cost_usd=float(cost),
        )


def _from_judgment(verdict: str, evidence: list[str], decided_by: str) -> IdentityDecision:
    if verdict == Verdict.SAME.value:
        return IdentityDecision(Verdict.SAME, f"judged_by_{decided_by}", evidence, offers_allowed=True)
    if verdict == Verdict.DIFFERENT.value:
        return IdentityDecision(Verdict.DIFFERENT, f"judged_by_{decided_by}", evidence)
    return IdentityDecision(Verdict.UNSURE, f"judged_by_{decided_by}", evidence)


def _query_view(model: ModelId) -> dict[str, Any]:
    return {
        "brand": model.brand,
        "model": model.raw.strip() or model.full,
        "core": model.core,
        "suffix": model.suffix,
    }


def _candidate_view(record: ExtractedRecord) -> dict[str, Any]:
    return {
        "url": record.url,
        "domain": record.domain,
        "title": record.title,
        "brand": record.brand,
        "model_fields": record.model_strings,
        "gtins": record.gtins,
        "breadcrumbs": record.breadcrumbs,
        "spec_sample": [f"{s.label}: {s.value}" for s in record.specs[:12]],
        "text_excerpt": record.page_text[:1500],
    }


def _question(model: ModelId, record: ExtractedRecord, decision: IdentityDecision) -> IdentityQuestion:
    return IdentityQuestion(
        query_brand=model.brand or "",
        query_model=model.raw or model.full,
        candidate=_candidate_view(record),
        evidence=decision.evidence,
    )


def _review_payload(model: ModelId, record: ExtractedRecord, decision: IdentityDecision) -> dict[str, Any]:
    return {
        "query_canonical": model.canonical_id,
        "query_model": model.raw or model.full,
        "candidate": {k: v for k, v in _candidate_view(record).items() if k != "text_excerpt"},
        "evidence": decision.evidence,
    }


def _spec(attribute: ResolvedAttribute) -> SpecOut:
    return SpecOut(
        key=attribute.key,
        label=attribute.label,
        value=attribute.value_text,
        value_num=attribute.value_num,
        unit=attribute.unit,
        confidence=attribute.confidence,
        status="disputed" if attribute.status == "disputed" else "resolved",
        sources=[
            SourceRef(
                url=s.get("url"),
                domain=str(s.get("domain")),
                fetched_at=s.get("fetched_at"),
                extractor=s.get("extractor"),
                trust=s.get("trust"),
            )
            for s in attribute.sources
        ],
        alternatives=attribute.alternatives,
    )


def _collect_sources(
    specs: list[SpecOut], offers: list[OfferOut], reviews: list[ReviewOut]
) -> list[SourceRef]:
    seen: dict[str, SourceRef] = {}
    for spec in specs:
        for source in spec.sources:
            if source.url and source.url not in seen:
                seen[source.url] = source
    for offer in offers:
        seen.setdefault(offer.url, offer.sources[0])
    for review in reviews:
        seen.setdefault(
            review.source_url,
            SourceRef(url=review.source_url, domain=review.domain, fetched_at=review.fetched_at),
        )
    return list(seen.values())
