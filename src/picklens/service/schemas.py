from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from picklens.domain import Intent


class ProductQuery(BaseModel):
    brand: str | None = Field(default=None, description="Brand, e.g. 'Samsung'")
    model: str | None = Field(
        default=None, description="Model code exactly as the user wrote it, e.g. 'RB38T600FSA/UA'"
    )
    query: str | None = Field(
        default=None, description="Free-text request; used only when brand/model are not given"
    )
    intent: Intent = Field(default=Intent.ALL)
    gtin: str | None = Field(
        default=None,
        description="EAN/GTIN barcode; when no model is given, the model is taken from pages carrying it",
    )
    city: str | None = Field(default=None, description="City to prefer for offers, e.g. 'Київ'")
    in_stock: bool = Field(default=False, description="Only offers that are in stock now")
    refresh: bool = Field(default=False, description="Ignore cached data and search the web again")

    @model_validator(mode="after")
    def needs_model_or_query(self) -> "ProductQuery":
        if not self.model and not self.query and not self.gtin:
            raise ValueError("one of model, query or gtin is required")
        return self


class SourceRef(BaseModel):
    url: str | None
    domain: str
    fetched_at: datetime | str | None = None
    extractor: str | None = None
    trust: float | None = None


class SpecOut(BaseModel):
    key: str
    label: str
    value: str
    value_num: float | None = None
    unit: str | None = None
    confidence: float
    status: Literal["resolved", "disputed"]
    sources: list[SourceRef]
    alternatives: list[dict[str, Any]] = Field(default_factory=list)


class OfferOut(BaseModel):
    shop: str
    domain: str
    source_type: str = Field(
        default="small_shop",
        description="manufacturer, top_retailer, aggregator, small_shop or classifieds (private ads)",
    )
    url: str
    price: Decimal | None
    currency: str
    availability: str
    condition: str
    city: str | None = Field(
        default=None,
        description="Seller location when the source states it (private ads); national shops have none",
    )
    checked_at: datetime
    identity: str
    confidence: float
    extractor: str
    sources: list[SourceRef]


class ReviewOut(BaseModel):
    text: str
    rating: float | None
    best_rating: float | None
    date: datetime | None
    source_url: str
    domain: str
    fetched_at: datetime
    confidence: float


class UnverifiedOffer(BaseModel):
    shop: str | None = None
    url: str | None = None
    price: Decimal | None = None
    currency: str = "UAH"
    availability: str = "unknown"
    condition: str = "new"
    city: str | None = None


class JudgmentRequest(BaseModel):
    id: str
    kind: Literal["identity", "extraction"]
    instructions: str
    query: dict[str, Any]
    candidate: dict[str, Any] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list)
    unverified_offers: list[UnverifiedOffer] = Field(
        default_factory=list,
        description="Prices on the candidate page, not used as offers until it is judged the same model",
    )
    page_markdown: str | None = None
    json_schema: dict[str, Any] | None = None


class ProductOut(BaseModel):
    canonical_id: str
    brand: str
    model: str
    display_model: str
    title: str | None = None
    gtins: list[str] = Field(default_factory=list)


class Freshness(BaseModel):
    served_from_cache: bool
    specs_refreshed_at: datetime | None = None
    offers_refreshed_at: datetime | None = None
    reviews_refreshed_at: datetime | None = None


class ProductAnswer(BaseModel):
    query: ProductQuery
    product: ProductOut | None
    confidence: float
    specs: list[SpecOut] = Field(default_factory=list)
    disputed_specs: list[SpecOut] = Field(default_factory=list)
    offers: list[OfferOut] = Field(default_factory=list)
    reviews: list[ReviewOut] = Field(default_factory=list)
    needs_judgment: list[JudgmentRequest] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    fetched_at: datetime | None = None
    freshness: Freshness
    total_cost_usd: float
    cost_breakdown: dict[str, float] = Field(default_factory=dict)
    trace_id: str
    warnings: list[str] = Field(default_factory=list)


class JudgmentSubmission(BaseModel):
    judgment_id: str
    verdict: Literal["same", "different", "unsure"]
    evidence: list[str] = Field(
        default_factory=list, description="Short quotes or facts that justify the verdict"
    )


class ExtractionSubmission(BaseModel):
    extraction_id: str
    data: dict[str, Any] = Field(
        description="Object that validates against the json_schema of the extraction request"
    )


class SubmissionResult(BaseModel):
    status: Literal[
        "stored",
        "rejected",
        "queued_for_review",
        "needs_extraction",
        "not_found",
        "already_resolved",
        "invalid",
    ]
    detail: str
    product: str | None = None
    facts_stored: int = 0
    offers_stored: int = 0
    reviews_stored: int = 0
