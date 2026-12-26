import argparse
import asyncio
import tempfile
from collections.abc import Iterator
from functools import partial
from itertools import batched
from pathlib import Path
from typing import Any, cast

import httpx
import osmium
from osmium.filter import IdFilter, KeyFilter
from osmium.osm import NODE, RELATION, WAY, Node, Relation, Way
from sqlalchemy import CursorResult, delete, func, insert, select

from pds.config import get_settings
from pds.db.models import MapPlace
from pds.db.session import Database
from pds.observability import configure_logging, get_logger
from pds.places import overture
from pds.places.categories import get_category_catalog
from pds.places.geo import Box
from pds.places.local_map import SETTLEMENT_RADIUS_KM
from pds.places.models import OPENSTREETMAP, OVERTURE
from pds.places.osm import PLACE_KEYS
from pds.places.streets import Streets, with_ukrainian_streets

log = get_logger(__name__)

BATCH_SIZE = 2000
DOWNLOAD_TIMEOUT_S = 120
RETRY_AFTER_S = 3600
SMALLEST_SHARE_OF_OLD = 0.5
USER_AGENT = "places-search/1.0"


async def download(url: str, target: Path) -> None:
    async with (
        httpx.AsyncClient(
            follow_redirects=True, timeout=DOWNLOAD_TIMEOUT_S, headers={"User-Agent": USER_AGENT}
        ) as client,
        client.stream("GET", url) as response,
    ):
        response.raise_for_status()
        with target.open("wb") as file:
            async for chunk in response.aiter_bytes(1 << 20):
                await asyncio.to_thread(file.write, chunk)


def _first_nodes(path: Path, ways: set[int]) -> dict[int, int]:
    found = osmium.FileProcessor(str(path), WAY).with_filter(IdFilter(ways))
    return {way.id: way.nodes[0].ref for way in found if isinstance(way, Way) and way.nodes}


def _positions(path: Path, nodes: set[int]) -> dict[int, tuple[float, float]]:
    found = osmium.FileProcessor(str(path), NODE).with_filter(IdFilter(nodes))
    return {node.id: (node.lat, node.lon) for node in found if isinstance(node, Node)}


def read_places(path: Path) -> Iterator[dict[str, Any]]:
    named = (
        osmium.FileProcessor(str(path), NODE | WAY | RELATION)
        .with_filter(KeyFilter("name"))
        .with_filter(KeyFilter(*PLACE_KEYS, "place"))
    )
    drawn: list[tuple[str, int, dict[str, str]]] = []
    way_nodes: dict[int, int] = {}
    for item in named:
        tags = {tag.k: tag.v for tag in item.tags}
        if "place" in tags and (tags["place"] not in SETTLEMENT_RADIUS_KM or not isinstance(item, Node)):
            del tags["place"]
            if not tags.keys() & set(PLACE_KEYS):
                continue
        if isinstance(item, Node):
            yield {"place_id": f"node/{item.id}", "lat": item.lat, "lng": item.lon, "tags": tags}
        elif isinstance(item, Way) and len(item.nodes):
            way_nodes[item.id] = item.nodes[0].ref
            drawn.append((f"way/{item.id}", item.id, tags))
        elif isinstance(item, Relation):
            outline = next((member.ref for member in item.members if member.type == "w"), None)
            if outline is not None:
                drawn.append((f"relation/{item.id}", outline, tags))
    way_nodes |= _first_nodes(path, {way for _, way, _ in drawn if way not in way_nodes})
    positions = _positions(path, set(way_nodes.values()))
    for place_id, way, tags in drawn:
        position = positions.get(way_nodes.get(way, 0))
        if position is not None:
            yield {"place_id": place_id, "lat": position[0], "lng": position[1], "tags": tags}


async def store(db: Database, country: str, source: str, places: Iterator[dict[str, Any]]) -> int:
    batches = batched(places, BATCH_SIZE)
    stored = 0
    async with db.session() as session:
        removed = await session.execute(
            delete(MapPlace).where(MapPlace.country == country, MapPlace.source == source)
        )
        while batch := await asyncio.to_thread(next, batches, None):
            await session.execute(
                insert(MapPlace),
                [{"country": country, "source": source, **place} for place in batch],
            )
            stored += len(batch)
        before = cast(CursorResult[Any], removed).rowcount
        if stored < max(before * SMALLEST_SHARE_OF_OLD, 1):
            raise ValueError(f"the new {country} {source} map has {stored} places instead of {before}")
    return stored


async def _from_osm(db: Database, country: str, url: str) -> int:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "map.osm.pbf"
        await download(url, path)
        return await store(db, country, OPENSTREETMAP, read_places(path))


async def _bounds(db: Database, country: str) -> Box:
    edges = (func.min(MapPlace.lat), func.min(MapPlace.lng), func.max(MapPlace.lat), func.max(MapPlace.lng))
    async with db.session() as session:
        found = await session.execute(
            select(*edges).where(MapPlace.country == country, MapPlace.source == OPENSTREETMAP)
        )
    south, west, north, east = found.one()
    if south is None:
        raise ValueError(f"no OpenStreetMap places of {country} to take its bounds from")
    return south, west, north, east


async def _streets(db: Database, country: str) -> Streets:
    street = MapPlace.tags["addr:street"].astext
    statement = select(street, func.count()).where(MapPlace.country == country, street.is_not(None))
    async with db.session() as session:
        found = await session.execute(statement.group_by(street))
        return Streets((name, times) for name, times in found)


async def _from_overture(db: Database, country: str) -> int:
    kinds = overture.get_kinds(get_settings().data_dir / "overture_kinds.yaml", get_category_catalog())
    async with httpx.AsyncClient(timeout=DOWNLOAD_TIMEOUT_S, headers={"User-Agent": USER_AGENT}) as client:
        files = await overture.newest_release(client)
    places = overture.read_places(files, country, await _bounds(db, country), kinds)
    if country == "UA":
        places = with_ukrainian_streets(places, await _streets(db, country))
    return await store(db, country, OVERTURE, places)


async def refresh(db: Database, downloads: dict[str, str]) -> bool:
    complete = True
    for country, url in downloads.items():
        for source, load in (
            (OPENSTREETMAP, partial(_from_osm, db, country, url)),
            (OVERTURE, partial(_from_overture, db, country)),
        ):
            try:
                log.info("places_map_updated", country=country, source=source, places=await load())
            except Exception:
                log.exception("places_map_failed", country=country, source=source)
                complete = False
    return complete


async def main(every_days: float | None) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    db = Database(settings.database_url)
    try:
        while True:
            complete = await refresh(db, settings.map_downloads)
            if not every_days:
                break
            await asyncio.sleep(every_days * 86400 if complete else RETRY_AFTER_S)
    finally:
        await db.dispose()


def run() -> None:
    parser = argparse.ArgumentParser(description="Keep an own copy of OpenStreetMap places for /v1/places")
    parser.add_argument("--every-days", type=float, default=None)
    asyncio.run(main(parser.parse_args().every_days))
