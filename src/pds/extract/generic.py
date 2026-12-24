from typing import Any

from lxml.html import HtmlElement
from pydantic import BaseModel, Field, ValidationError

from pds.domain import ExtractedRecord, OfferData, ReviewData, SpecItem
from pds.extract.markdown import relevant_markdown
from pds.extract.structured import (
    article_from_json_ld,
    merge_records,
    page_breadcrumbs,
    page_image,
    page_title,
    parse_html,
    record_from_json_ld,
    record_from_microdata,
    record_from_opengraph,
    spec_tables,
    visible_text,
)
from pds.extract.values import availability_from, currency_from, parse_date, parse_price
from pds.registry import domain_of


class SpecPair(BaseModel):
    label: str = Field(description="Attribute name exactly as on the page")
    value: str = Field(description="Attribute value with its unit, exactly as on the page")


class ReviewPayload(BaseModel):
    text: str = Field(description="Review text without the author's name")
    rating: float | None = Field(default=None, description="Rating given by the reviewer")
    best_rating: float | None = Field(default=5, description="Maximum possible rating")
    date: str | None = Field(default=None, description="Publication date, ISO 8601 if possible")


class ExtractionPayload(BaseModel):
    title: str | None = Field(default=None, description="Product title from the page")
    brand: str | None = None
    model: str | None = Field(
        default=None, description="Manufacturer model code (MPN) exactly as on the page"
    )
    gtin: list[str] = Field(default_factory=list, description="EAN/GTIN barcodes printed on the page")
    breadcrumbs: list[str] = Field(default_factory=list)
    specs: list[SpecPair] = Field(default_factory=list)
    price: str | None = Field(default=None, description="Current price as shown, e.g. '25 999 грн'")
    currency: str | None = Field(default="UAH")
    availability: str | None = Field(
        default=None, description="in_stock, out_of_stock, preorder, on_order or the text shown on the page"
    )
    condition: str | None = Field(default="new", description="new or used")
    seller: str | None = Field(default=None, description="Shop or seller name")
    city: str | None = Field(default=None, description="Seller city for classifieds")
    reviews: list[ReviewPayload] = Field(default_factory=list)


EXTRACTION_SCHEMA: dict[str, Any] = ExtractionPayload.model_json_schema()


def extract_structured(url: str, html: str, *, tree: HtmlElement | None = None) -> ExtractedRecord | None:
    parsed = tree if tree is not None else parse_html(html)
    if parsed is None:
        return None
    base = ExtractedRecord(
        url=url,
        domain=domain_of(url),
        extractor="html",
        title=page_title(parsed),
        specs=spec_tables(parsed),
        page_text=visible_text(parsed),
        image_url=page_image(parsed, url),
    )
    json_ld = record_from_json_ld(parsed, url)
    microdata = record_from_microdata(parsed, url)
    opengraph = record_from_opengraph(parsed, url)
    primary = json_ld or microdata or opengraph
    if primary is None:
        page = merge_records(base, article_from_json_ld(parsed, url))
        page.breadcrumbs = page_breadcrumbs(parsed)
        page.extractor = "html" if page.specs else "html_title"
        return page
    others = [r for r in (microdata, opengraph, base) if r is not primary]
    merged = merge_records(primary, *others)
    merged.title = base.title or merged.title
    merged.breadcrumbs = merged.breadcrumbs or page_breadcrumbs(parsed)
    return merged


def is_sufficient(record: ExtractedRecord | None, wants_specs: bool, wants_offers: bool) -> bool:
    if record is None:
        return False
    has_identity = bool(record.model_strings or record.gtins or record.title)
    has_specs = len(record.specs) >= 3
    has_offer = any(o.price is not None for o in record.offers)
    if wants_specs and wants_offers:
        return has_identity and (has_specs or has_offer)
    if wants_specs:
        return has_identity and has_specs
    if wants_offers:
        return has_identity and has_offer
    return has_identity


def extraction_task(url: str, html: str) -> dict[str, Any]:
    return {"url": url, "page_markdown": relevant_markdown(html), "schema": EXTRACTION_SCHEMA}


def record_from_payload(
    url: str, data: dict[str, Any], extractor: str, page_text: str = ""
) -> ExtractedRecord:
    try:
        payload = ExtractionPayload.model_validate(data)
    except ValidationError as exc:
        raise ValueError(f"extraction does not match the schema: {exc.errors()[:3]}") from exc
    offers = []
    price = parse_price(payload.price)
    if price is not None or payload.availability:
        offers.append(
            OfferData(
                price=price,
                currency=currency_from(payload.currency),
                availability=availability_from(payload.availability),
                shop=payload.seller,
                condition="used"
                if (payload.condition or "").lower().startswith(("used", "б/у", "вжив"))
                else "new",
                city=payload.city,
                url=url,
                snippet=f"price={payload.price}; availability={payload.availability}"[:300],
            )
        )
    return ExtractedRecord(
        url=url,
        domain=domain_of(url),
        extractor=extractor,
        title=payload.title,
        brand=payload.brand,
        model_strings=[payload.model] if payload.model else [],
        gtins=payload.gtin,
        breadcrumbs=payload.breadcrumbs,
        specs=[
            SpecItem(label=s.label, value=s.value, snippet=f"{s.label}: {s.value}") for s in payload.specs
        ],
        offers=offers,
        reviews=[
            ReviewData(
                text=r.text,
                rating=r.rating,
                best_rating=r.best_rating,
                published_at=parse_date(r.date),
            )
            for r in payload.reviews
            if r.text.strip()
        ],
        page_text=page_text,
    )
