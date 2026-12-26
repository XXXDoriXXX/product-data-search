from itertools import combinations
from typing import NamedTuple

from pds.domain import SearchHit
from pds.places.merge import merge, place_in, ranked
from pds.places.models import Place
from pds.places.osm import OpenStreetMap
from pds.search.base import Locale
from pds.search.urls import is_web_address

LONGEST_CITY_WORDS = 3


def splits(query: str) -> list[tuple[str, str]]:
    asked = query.split()
    found = []
    for start, end in combinations(range(len(asked) + 1), 2):
        rest = asked[:start] + asked[end:]
        if rest and end - start <= LONGEST_CITY_WORDS:
            found.append((" ".join(asked[start:end]), " ".join(rest)))
    return sorted(found, key=lambda split: (-len(split[0].split()), -query.rfind(split[0])))


def _hit(place: Place, rank: int) -> SearchHit | None:
    url = place.website or place.instagram or place.facebook
    if url is None or not is_web_address(url):
        return None
    about = (place.category, place.city, place.address, place.phone)
    return SearchHit(
        url=url, title=place.name, snippet=", ".join(filter(None, about)), provider="places", rank=rank
    )


class OwnPlaces(NamedTuple):
    cities: list[str]
    hits: list[SearchHit]


NO_PLACES = OwnPlaces([], [])


class Directory:
    def __init__(self, maps: OpenStreetMap) -> None:
        self._maps = maps

    async def search(self, query: str, limit: int, locale: Locale) -> OwnPlaces:
        country, language = locale.country.upper(), locale.language.lower()
        if not await self._maps.has_own_copy(country):
            return NO_PLACES
        choices = splits(query)
        areas = await self._maps.cities([city for city, _ in choices], country)
        for city, asked in choices:
            area = areas.get(city.lower())
            if area is None:
                continue
            found = merge(
                await self._maps.in_area(asked, area, country, language), self._maps.generic_words(asked)
            )
            places = ranked(place_in(area, area.name, found, False, 0), asked, False, limit, limit)
            hits = [_hit(place, rank) for rank, place in enumerate(places, 1) if place.matches_query]
            return OwnPlaces([city, *area.names], [hit for hit in hits if hit is not None])
        return NO_PLACES
