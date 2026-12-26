from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Intent(StrEnum):
    SPECS = "specs"
    OFFERS = "offers"
    REVIEWS = "reviews"
    USED = "used"
    ALL = "all"


class Verdict(StrEnum):
    SAME = "same"
    SAME_VARIANT = "same_variant"
    DIFFERENT = "different"
    UNSURE = "unsure"
    NEEDS_JUDGMENT = "needs_judgment"


class Availability(StrEnum):
    IN_STOCK = "in_stock"
    OUT_OF_STOCK = "out_of_stock"
    PREORDER = "preorder"
    ON_ORDER = "on_order"
    UNKNOWN = "unknown"


class SourceType(StrEnum):
    MANUFACTURER = "manufacturer"
    SUPPLIER_FEED = "supplier_feed"
    TOP_RETAILER = "top_retailer"
    AGGREGATOR = "aggregator"
    SMALL_SHOP = "small_shop"
    CLASSIFIEDS = "classifieds"
    FORUM = "forum"


class SearchHit(BaseModel):
    url: str
    title: str = ""
    snippet: str = ""
    provider: str
    rank: int = 0
    price: Decimal | None = None
    payload: dict[str, Any] | None = None


class FetchRequest(BaseModel):
    url: str
    min_level: int | None = None
    max_level: int | None = None
    allow_escalation: bool = True
    headers: dict[str, str] = Field(default_factory=dict)
    method: str = "GET"
    body: str | None = None
    render_wait_selector: str | None = None
    capture_json: bool = False
    binary: bool = False
    crawl: bool = False
    public_only: bool = False
    run_scripts: bool | None = None
    image_languages: str | None = None


class FetchResult(BaseModel):
    url: str
    final_url: str
    status: int
    body: str
    content_type: str = ""
    level: int
    fetched_at: datetime
    elapsed_ms: int = 0
    bytes_downloaded: int = 0
    blocked: bool = False
    block_reason: str | None = None
    error: str | None = None
    retry_after_s: int | None = None
    cost_usd: float = 0.0
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    captured_json: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None and not self.blocked and 200 <= self.status < 300


class SpecItem(BaseModel):
    label: str
    value: str
    group: str | None = None
    snippet: str = ""


class OfferData(BaseModel):
    price: Decimal | None = None
    currency: str = "UAH"
    availability: Availability = Availability.UNKNOWN
    shop: str | None = None
    condition: str = "new"
    city: str | None = None
    url: str | None = None
    snippet: str = ""


class ReviewData(BaseModel):
    text: str
    rating: float | None = None
    best_rating: float | None = 5.0
    published_at: datetime | None = None


class ExtractedRecord(BaseModel):
    url: str
    domain: str
    extractor: str
    title: str | None = None
    brand: str | None = None
    model_strings: list[str] = Field(default_factory=list)
    gtins: list[str] = Field(default_factory=list)
    breadcrumbs: list[str] = Field(default_factory=list)
    specs: list[SpecItem] = Field(default_factory=list)
    offers: list[OfferData] = Field(default_factory=list)
    reviews: list[ReviewData] = Field(default_factory=list)
    rating_value: float | None = None
    rating_count: int | None = None
    description: str | None = None
    image_url: str | None = None
    page_text: str = ""


class PriceKind(StrEnum):
    EXACT = "exact"
    FROM = "from"
    WHOLESALE = "wholesale"


class Listing(BaseModel):
    title: str
    url: str
    domain: str
    shop: str
    price: Decimal | None = None
    currency: str = "UAH"
    old_price: Decimal | None = None
    price_kind: PriceKind = PriceKind.EXACT
    negotiable: bool = False
    offers_count: int | None = None
    rating: float | None = None
    rating_count: int | None = None
    seller_positive_percent: float | None = None
    seller_reviews: int | None = None
    relevance: float | None = None
    availability: Availability = Availability.UNKNOWN
    condition: str = "new"
    city: str | None = None
    details: str = ""
    image_url: str | None = None
