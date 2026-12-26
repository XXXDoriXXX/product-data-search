import asyncio
import hashlib
import itertools
import json
from collections.abc import Sequence
from typing import Any

import httpx
from redis.asyncio import Redis

from pds.fetch.state import RedisRateLimiter
from pds.places.categories import Category, CategoryCatalog
from pds.places.geo import Area, box_around
from pds.places.local_map import LocalMap
from pds.places.models import Place
from pds.places.overture import SOURCE as OVERTURE
from pds.places.words import mentions, stem, words

REQUESTS_PER_S = 1.0
BURST = 4
MAX_WAIT_S = 1.0
SERVER_TIMEOUT_S = 4
ATTEMPTS = 2
PAUSE_S = 1.0
CACHE_TTL_S = 7 * 24 * 3600
MAX_ELEMENTS = 400
PLACE_KEYS = ("amenity", "shop", "tourism", "leisure", "craft", "healthcare", "office")
SOURCE = "openstreetmap"
ATTRIBUTION = (
    "Map data © OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright; "
    "Overture Maps Foundation, https://docs.overturemaps.org/attribution"
)
PHONE_TAGS = ("phone", "contact:phone", "mobile", "contact:mobile")
WEBSITE_TAGS = ("website", "contact:website", "url")


def by_category(category: Category) -> str:
    if "cuisine" in category.tags:
        return f'["cuisine"~"{category.tags["cuisine"]}"]'
    return "".join(f'["{key}"="{value}"]' for key, value in category.tags.items())


def name_parts(query: str) -> list[str]:
    asked = [stem(word) for word in query.lower().split() if words(word)]
    letters = ("".join(c for c in word if c.isalnum()) for word in asked)
    return [word for word in letters if word]


def by_name(query: str) -> str:
    filters = "".join(f'["name"~"{part}",i]' for part in name_parts(query))
    return f'{filters}[~"^({"|".join(PLACE_KEYS)})$"~"."]' if filters else ""


def overpass_query(selectors: Sequence[tuple[str, str]]) -> str:
    parts = "".join(f"nwr[name]{selector}({where});" for selector, where in selectors if selector)
    return f"[out:json][timeout:{SERVER_TIMEOUT_S}];({parts});out center tags {MAX_ELEMENTS};"


def in_box(area: Area) -> str:
    return ",".join(f"{edge:.5f}" for edge in area.box())


def around(area: Area, radius_km: float) -> str:
    return f"around:{int(radius_km * 1000)},{area.lat:.5f},{area.lng:.5f}"


def _first(tags: dict[str, str], keys: Sequence[str]) -> str | None:
    value = next((tags[key] for key in keys if tags.get(key)), None)
    return value.split(";")[0].strip() if value else None


def _social(tags: dict[str, str], site: str) -> str | None:
    value = _first(tags, (f"contact:{site}", site))
    if value is None or value.startswith("http"):
        return value
    return f"https://www.{site}.com/{value.removeprefix('@').strip('/')}/"


def parse_overpass(
    payload: dict[str, Any], catalog: CategoryCatalog, query: str, wanted: Sequence[Category], language: str
) -> list[Place]:
    related = catalog.related(list(wanted))
    places = []
    for element in payload.get("elements", []):
        tags: dict[str, str] = element.get("tags") or {}
        center = element.get("center") or element
        name = tags.get(f"name:{language}") or tags.get("name")
        if not name or "lat" not in center:
            continue
        matches = mentions(tags["name"], query) or any(c.describes(tags) for c in wanted)
        if not matches and not any(c.describes(tags) for c in related):
            continue
        street = tags.get("addr:street") or tags.get("addr:place")
        address = ", ".join(filter(None, [street, tags.get("addr:housenumber")])) if street else None
        from_overture = element["type"] == OVERTURE
        category = catalog.of(tags)
        places.append(
            Place(
                name=name,
                address=address or tags.get("addr:full"),
                city=tags.get("addr:city"),
                lat=center["lat"],
                lng=center["lon"],
                phone=_first(tags, PHONE_TAGS),
                website=_first(tags, WEBSITE_TAGS),
                instagram=_social(tags, "instagram"),
                facebook=_social(tags, "facebook"),
                opening_hours=tags.get("opening_hours"),
                category=category.name(language) if category else None,
                matches_query=matches,
                source=OVERTURE if from_overture else SOURCE,
                source_urls=[]
                if from_overture
                else [f"https://www.openstreetmap.org/{element['type']}/{element['id']}"],
            )
        )
    return places


class OpenStreetMap:
    def __init__(
        self,
        urls: Sequence[str],
        client: httpx.AsyncClient,
        limiter: RedisRateLimiter,
        catalog: CategoryCatalog,
        redis: Redis,
        local: LocalMap,
    ) -> None:
        self._urls = urls
        self._client = client
        self._limiter = limiter
        self._catalog = catalog
        self._redis = redis
        self._local = local

    async def _ask(self, query: str) -> dict[str, Any]:
        key = "places:osm:" + hashlib.sha256(query.encode("utf-8")).hexdigest()
        cached = await self._redis.get(key)
        if cached is not None:
            saved: dict[str, Any] = json.loads(cached)
            return saved
        payload = await self._from_servers(query)
        await self._redis.set(key, json.dumps(payload), ex=CACHE_TTL_S)
        return payload

    async def _from_servers(self, query: str) -> dict[str, Any]:
        failure: Exception = ValueError("no Overpass server is configured")
        for attempt, url in itertools.product(range(ATTEMPTS), self._urls):
            if attempt and url == self._urls[0]:
                await asyncio.sleep(PAUSE_S)
            try:
                await self._limiter.acquire(url, REQUESTS_PER_S, BURST, max_wait_s=MAX_WAIT_S)
                response = await self._client.post(url, data={"data": query})
                payload: dict[str, Any] = response.raise_for_status().json()
                if "runtime error" in str(payload.get("remark", "")):
                    raise ValueError("Overpass ran out of time")
                return payload
            except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                failure = exc
        raise failure

    async def has_own_copy(self, country: str) -> bool:
        return await self._local.covers(country)

    async def cities(self, names: Sequence[str], country: str) -> dict[str, Area]:
        return await self._local.cities(names, country)

    def generic_words(self, query: str) -> frozenset[str]:
        return self._catalog.generic_words(query)

    async def in_area(self, query: str, area: Area, country: str, language: str) -> list[Place]:
        wanted = self._catalog.matching(query)
        if await self._local.covers(country):
            payload = await self._local.elements(country, name_parts(query), wanted, area.box())
        else:
            selectors = [(by_category(c), in_box(area)) for c in wanted] + [(by_name(query), in_box(area))]
            payload = await self._ask(overpass_query(selectors))
        return parse_overpass(payload, self._catalog, query, wanted, language)

    async def nearby(
        self, query: str, area: Area, radius_km: float, country: str, language: str
    ) -> list[Place]:
        wanted = self._catalog.matching(query)
        related = self._catalog.related(wanted)
        if await self._local.covers(country):
            wide = box_around(area.lat, area.lng, radius_km)
            payload = await self._local.elements(
                country, name_parts(query), wanted, wide, related, area.box()
            )
        else:
            selectors = [(by_category(c), around(area, radius_km)) for c in wanted]
            selectors.append((by_name(query), around(area, radius_km)))
            selectors += [(by_category(c), in_box(area)) for c in related]
            payload = await self._ask(overpass_query(selectors))
        return parse_overpass(payload, self._catalog, query, wanted, language)
