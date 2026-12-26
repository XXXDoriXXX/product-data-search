from typing import Any

import httpx

from pds.places.geo import Area
from pds.places.models import Place
from pds.search.base import ProviderUnavailable

MAPS_URL = "https://google.serper.dev/maps"
SOURCE = "google_maps"
CITY_ZOOM = 13


def _hours(value: Any) -> str | None:
    if isinstance(value, dict):
        return "; ".join(f"{day}: {hours}" for day, hours in value.items()) or None
    return str(value) if value else None


def parse_maps(payload: dict[str, Any]) -> list[Place]:
    places = []
    for found in payload.get("places") or []:
        if not found.get("title"):
            continue
        cid = found.get("cid")
        map_url = f"https://www.google.com/maps?cid={cid}" if cid else None
        count = found.get("ratingCount")
        places.append(
            Place(
                name=found["title"],
                address=found.get("address"),
                lat=found.get("latitude"),
                lng=found.get("longitude"),
                phone=found.get("phoneNumber"),
                website=found.get("website"),
                rating=found.get("rating"),
                rating_count=int(count) if count is not None else None,
                opening_hours=_hours(found.get("openingHours")),
                category=found.get("type") or found.get("category"),
                map_url=map_url,
                source=SOURCE,
                source_urls=[map_url] if map_url else [],
            )
        )
    return places


class GoogleMaps:
    name = "serper_maps"

    def __init__(self, api_key: str | None, cost_per_query_usd: float, client: httpx.AsyncClient) -> None:
        self._api_key = api_key
        self.cost_per_query_usd = cost_per_query_usd
        self._client = client

    @property
    def available(self) -> bool:
        return bool(self._api_key)

    async def search(
        self, query: str, city: str | None, area: Area | None, country: str, language: str
    ) -> list[Place]:
        if not self._api_key:
            raise ProviderUnavailable("SERPER_API_KEY is not set")
        body: dict[str, Any] = {
            "q": f"{query} {city}" if city else query,
            "gl": country.lower(),
            "hl": language.lower(),
        }
        if area is not None:
            body["ll"] = f"@{area.lat},{area.lng},{CITY_ZOOM}z"
        response = await self._client.post(MAPS_URL, headers={"X-API-KEY": self._api_key}, json=body)
        if response.status_code in (401, 403):
            raise ProviderUnavailable(f"serper rejected the key: {response.status_code}")
        return parse_maps(response.raise_for_status().json())
