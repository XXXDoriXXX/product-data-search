from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, and_, func, or_, select

from pds.db.models import MapPlace
from pds.db.session import Database
from pds.places.categories import Category
from pds.places.geo import Area, Box

MAX_PLACES = 2000
SETTLEMENT_RADIUS_KM = {"city": 10.0, "town": 5.0, "village": 3.0, "hamlet": 2.0}
NAME_TAGS = ("name", "name:uk", "name:en", "name:pl", "name:ru")


def _in_box(box: Box) -> ColumnElement[bool]:
    south, west, north, east = box
    return and_(MapPlace.lat.between(south, north), MapPlace.lng.between(west, east))


def _described_by(category: Category) -> ColumnElement[bool]:
    if "cuisine" in category.tags:
        return and_(MapPlace.tags["cuisine"].astext.contains(category.tags["cuisine"], autoescape=True))
    return MapPlace.tags.contains(category.tags)


def _named(name_parts: Sequence[str]) -> ColumnElement[bool]:
    name = MapPlace.tags["name"].astext
    return and_(*(name.icontains(part, autoescape=True) for part in name_parts))


def _element(place: MapPlace) -> dict[str, Any]:
    kind, number = place.place_id.split("/")
    return {"type": kind, "id": number, "lat": place.lat, "lon": place.lng, "tags": place.tags}


def _population(place: MapPlace) -> int:
    written = "".join(filter(str.isascii, filter(str.isdigit, place.tags.get("population", ""))))
    return int(written[:9] or 0)


def _names(place: MapPlace) -> list[str]:
    return list(dict.fromkeys(place.tags[tag] for tag in NAME_TAGS if tag in place.tags))


def _town(place: MapPlace) -> Area:
    return Area(
        lat=place.lat,
        lng=place.lng,
        radius_km=SETTLEMENT_RADIUS_KM[place.tags["place"]],
        name=place.tags["name"],
        names=_names(place),
    )


class LocalMap:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def covers(self, country: str) -> bool:
        async with self._db.session() as session:
            found = await session.execute(
                select(MapPlace.place_id).where(MapPlace.country == country).limit(1)
            )
        return found.first() is not None

    async def cities(self, names: Sequence[str], country: str) -> dict[str, Area]:
        asked = {name.strip().lower() for name in names}
        named = or_(*(func.lower(MapPlace.tags[tag].astext).in_(asked) for tag in NAME_TAGS))
        statement = select(MapPlace).where(
            MapPlace.country == country.upper(), MapPlace.tags.has_key("place"), named
        )
        async with self._db.session() as session:
            found = (await session.execute(statement)).scalars().all()
        towns = [place for place in found if place.tags["place"] in SETTLEMENT_RADIUS_KM]
        towns.sort(key=lambda place: (SETTLEMENT_RADIUS_KM[place.tags["place"]], _population(place)))
        return {name.lower(): _town(place) for place in towns for name in _names(place)}

    async def elements(
        self,
        country: str,
        name_parts: Sequence[str],
        wanted: Sequence[Category],
        box: Box,
        related: Sequence[Category] = (),
        related_box: Box | None = None,
    ) -> dict[str, Any]:
        choices = [_described_by(category) for category in wanted]
        if name_parts:
            choices.append(_named(name_parts))
        places = and_(_in_box(box), or_(*choices))
        if related and related_box:
            places = or_(places, and_(_in_box(related_box), or_(*map(_described_by, related))))
        statement = (
            select(MapPlace)
            .where(MapPlace.country == country, ~MapPlace.tags.has_key("place"), places)
            .limit(MAX_PLACES)
        )
        async with self._db.session() as session:
            found = (await session.execute(statement)).scalars().all()
        return {"elements": [_element(place) for place in found]}
