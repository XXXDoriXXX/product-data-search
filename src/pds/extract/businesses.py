import html
from collections.abc import Iterator
from typing import Any

from lxml.html import HtmlElement
from pydantic import BaseModel

from pds.extract.structured import _as_list, _dict, _float, _text_of, _types, json_ld_nodes

NOT_A_BUSINESS = frozenset(
    {
        *("website", "webpage", "webapplication", "softwareapplication", "person", "product", "event"),
        *("breadcrumblist", "listitem", "itemlist", "article", "newsarticle", "blogposting", "offer"),
        *("imageobject", "videoobject", "faqpage", "question", "searchaction", "collectionpage", "service"),
        *("city", "country", "administrativearea", "postaladdress", "review", "menu", "menusection"),
    }
)


class BusinessData(BaseModel):
    name: str
    general: bool
    kinds: list[str]
    street: str | None = None
    city: str | None = None
    lat: float | None = None
    lng: float | None = None
    phone: str | None = None
    url: str | None = None
    links: list[str] = []
    rating: float | None = None
    rating_count: int | None = None
    opening_hours: str | None = None


def _nodes(tree: HtmlElement) -> Iterator[dict[str, Any]]:
    for node in json_ld_nodes(tree):
        yield node
        item = node.get("item")
        if isinstance(item, dict):
            yield item


def _opening_hours(node: dict[str, Any]) -> str | None:
    plain = [str(value) for value in _as_list(node.get("openingHours")) if value]
    if plain:
        return "; ".join(plain)
    spans = []
    for period in _as_list(node.get("openingHoursSpecification")):
        if isinstance(period, dict) and period.get("opens") and period.get("closes"):
            days = [str(day).rsplit("/", 1)[-1][:2] for day in _as_list(period.get("dayOfWeek"))]
            spans.append(f"{','.join(days)} {period['opens']}-{period['closes']}".strip())
    return "; ".join(spans) or None


def local_businesses(tree: HtmlElement) -> list[BusinessData]:
    found: list[BusinessData] = []
    for node in _nodes(tree):
        kinds = _types(node)
        name = _text_of(node.get("name"))
        if not kinds or kinds & NOT_A_BUSINESS or not name:
            continue
        address = next(iter(_as_list(node.get("address"))), None)
        parts = _dict(address)
        geo = _dict(node.get("geo"))
        rating = _dict(node.get("aggregateRating"))
        count = _float(rating.get("reviewCount") or rating.get("ratingCount"))
        found.append(
            BusinessData(
                name=html.unescape(name),
                general=kinds <= {"organization", "corporation", "brand"},
                kinds=sorted(kinds),
                street=_text_of(parts.get("streetAddress")) if parts else _text_of(address),
                city=_text_of(parts.get("addressLocality")),
                lat=_float(geo.get("latitude")),
                lng=_float(geo.get("longitude")),
                phone=_text_of(node.get("telephone")),
                url=_text_of(node.get("url")),
                links=[str(link) for link in _as_list(node.get("sameAs")) if link],
                rating=_float(rating.get("ratingValue")),
                rating_count=int(count) if count else None,
                opening_hours=_opening_hours(node),
            )
        )
    return found
