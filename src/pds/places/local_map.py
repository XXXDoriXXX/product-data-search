from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, and_, or_, select

from pds.db.models import MapPlace
from pds.db.session import Database
from pds.places.categories import Category
from pds.places.geo import Box

MAX_PLACES = 2000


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
    kind, number = place.osm_id.split("/")
    return {"type": kind, "id": number, "lat": place.lat, "lon": place.lng, "tags": place.tags}


class LocalMap:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def covers(self, country: str) -> bool:
        async with self._db.session() as session:
            found = await session.execute(select(MapPlace.osm_id).where(MapPlace.country == country).limit(1))
        return found.first() is not None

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
        statement = select(MapPlace).where(MapPlace.country == country, places).limit(MAX_PLACES)
        async with self._db.session() as session:
            found = (await session.execute(statement)).scalars().all()
        return {"elements": [_element(place) for place in found]}
