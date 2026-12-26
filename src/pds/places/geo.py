import math
from typing import Any

import httpx
from pydantic import BaseModel

from pds.fetch.state import RedisRateLimiter

EARTH_RADIUS_KM = 6371.0
REQUESTS_PER_S = 1.0
MAX_WAIT_S = 2.0
OUTLINE_PRECISION_DEG = 0.0005
CITY_WITHOUT_OUTLINE_KM = 5.0
KM_PER_DEGREE = 111.0
NAMESAKES = 5

Ring = list[tuple[float, float]]
Box = tuple[float, float, float, float]


class Area(BaseModel):
    lat: float
    lng: float
    radius_km: float
    name: str | None = None
    names: list[str] = []
    region: str | None = None
    other_regions: list[str] = []
    rings: list[Ring] = []
    outline_box: Box | None = None

    def box(self) -> Box:
        return self.outline_box or box_around(self.lat, self.lng, self.radius_km)

    def reach_km(self) -> float:
        south, west, north, east = self.box()
        return max(self.distance_km(south, west), self.distance_km(north, east))

    def contains(self, lat: float, lng: float) -> bool:
        if not self.rings:
            return self.distance_km(lat, lng) <= self.radius_km
        return sum(_inside(ring, lat, lng) for ring in self.rings) % 2 == 1

    def distance_km(self, lat: float, lng: float) -> float:
        a, b = math.radians(self.lat), math.radians(lat)
        half = (
            math.sin((b - a) / 2) ** 2
            + math.cos(a) * math.cos(b) * math.sin(math.radians(lng - self.lng) / 2) ** 2
        )
        return round(2 * EARTH_RADIUS_KM * math.asin(math.sqrt(half)), 2)


def box_around(lat: float, lng: float, radius_km: float) -> Box:
    high = radius_km / KM_PER_DEGREE
    wide = high / max(math.cos(math.radians(lat)), 0.01)
    return lat - high, lng - wide, lat + high, lng + wide


def _inside(ring: Ring, lat: float, lng: float) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1], strict=True):
        if (y1 > lat) != (y2 > lat) and lng < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def parse_areas(found: list[dict[str, Any]]) -> Area | None:
    if not found:
        return None
    first = parse_area(found[0])
    namesakes = [_region(item) for item in found[1:] if item.get("name") == first.name]
    others = [region for region in dict.fromkeys(namesakes) if region and region != first.region]
    return first.model_copy(update={"other_regions": others})


def _region(found: dict[str, Any]) -> str | None:
    region: str | None = (found.get("address") or {}).get("state")
    return region


def parse_area(found: dict[str, Any]) -> Area:
    outline = found.get("geojson") or {}
    drawn = outline.get("coordinates") or []
    shapes = {"Polygon": [drawn], "MultiPolygon": drawn}.get(outline.get("type", ""), [])
    rings = [[(float(x), float(y)) for x, y in ring] for shape in shapes for ring in shape]
    south, north, west, east = (float(edge) for edge in found["boundingbox"])
    names = [found.get("name"), *(found.get("namedetails") or {}).values()]
    return Area(
        lat=float(found["lat"]),
        lng=float(found["lon"]),
        radius_km=CITY_WITHOUT_OUTLINE_KM,
        name=found.get("name"),
        region=_region(found),
        names=list(dict.fromkeys(name for name in names if name)),
        rings=rings,
        outline_box=(south, west, north, east) if rings else None,
    )


class Geocoder:
    def __init__(self, url: str, client: httpx.AsyncClient, limiter: RedisRateLimiter) -> None:
        self._url = url
        self._client = client
        self._limiter = limiter

    async def city(self, name: str, country: str, language: str) -> Area | None:
        towns = await self._ask(name, country, language, featureType="settlement")
        if towns:
            return parse_areas(towns)
        anything = await self._ask(name, country, language)
        return parse_areas([item for item in anything if item.get("category") == "place"])

    async def _ask(self, name: str, country: str, language: str, **only: str) -> list[dict[str, Any]]:
        await self._limiter.acquire("nominatim", REQUESTS_PER_S, 2, max_wait_s=MAX_WAIT_S)
        response = await self._client.get(
            self._url,
            params={
                "q": name,
                "countrycodes": country.lower(),
                **only,
                "format": "jsonv2",
                "limit": NAMESAKES,
                "addressdetails": 1,
                "namedetails": 1,
                "polygon_geojson": 1,
                "polygon_threshold": OUTLINE_PRECISION_DEG,
                "accept-language": language,
            },
        )
        found: list[dict[str, Any]] = response.raise_for_status().json()
        return found
