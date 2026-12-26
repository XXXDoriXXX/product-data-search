import re
from collections import defaultdict
from collections.abc import Iterable
from urllib.parse import quote_plus

from pds.places.geo import Area
from pds.places.models import Place
from pds.places.words import mentions, words

SAME_PLACE_KM = 0.3
PHONE_DIGITS = 9
SOCIAL_SITES = ("instagram", "facebook")
MERGED_FIELDS = tuple(
    name for name in Place.model_fields if name not in ("name", "source", "source_urls", "matches_query")
)


def _phone_key(place: Place) -> str | None:
    digits = re.sub(r"\D", "", place.phone or "")
    return digits[-PHONE_DIGITS:] if len(digits) >= PHONE_DIGITS else None


def _distance(a: Place, b: Place) -> float | None:
    if a.lat is None or a.lng is None or b.lat is None or b.lng is None:
        return None
    return Area(lat=a.lat, lng=a.lng, radius_km=0).distance_km(b.lat, b.lng)


def _own_words(name: str, generic: frozenset[str]) -> frozenset[str]:
    return frozenset(words(name)) - generic


def is_same(a: Place, b: Place, generic: frozenset[str]) -> bool:
    distance = _distance(a, b)
    if distance is not None and distance > SAME_PLACE_KM:
        return False
    if any(getattr(a, site) and getattr(a, site) == getattr(b, site) for site in SOCIAL_SITES):
        return True
    if _phone_key(a) is not None and _phone_key(a) == _phone_key(b):
        return True
    own = _own_words(a.name, generic)
    if own:
        return own == _own_words(b.name, generic)
    return distance is not None and words(a.name) == words(b.name)


def _keys(place: Place, generic: frozenset[str]) -> list[tuple[str, str | frozenset[str] | None]]:
    sites = [(site, getattr(place, site)) for site in SOCIAL_SITES]
    name = _own_words(place.name, generic) or frozenset(words(place.name))
    return [key for key in [*sites, ("phone", _phone_key(place)), ("name", name)] if key[1]]


def _joined(known: Place, place: Place) -> Place:
    missing = {
        field: getattr(place, field)
        for field in MERGED_FIELDS
        if getattr(known, field) is None and getattr(place, field) is not None
    }
    return known.model_copy(
        update={
            **missing,
            "matches_query": known.matches_query or place.matches_query,
            "source_urls": list(dict.fromkeys([*known.source_urls, *place.source_urls])),
        }
    )


def merge(places: Iterable[Place], generic: frozenset[str]) -> list[Place]:
    merged: list[Place] = []
    alike: defaultdict[tuple[str, str | frozenset[str] | None], set[int]] = defaultdict(set)
    for place in places:
        candidates = sorted({i for key in _keys(place, generic) for i in alike[key]})
        index = next((i for i in candidates if is_same(merged[i], place, generic)), len(merged))
        if index == len(merged):
            merged.append(place)
        else:
            merged[index] = _joined(merged[index], place)
        for key in _keys(merged[index], generic):
            alike[key].add(index)
    return merged


def contacts(place: Place) -> int:
    return sum(v is not None for v in (place.phone, place.website, place.instagram, place.facebook))


def _map_url(place: Place, city: str | None) -> str:
    where = ", ".join(filter(None, (place.name, place.address, city or place.city)))
    return f"https://www.google.com/maps/search/?api=1&query={quote_plus(where)}"


def place_in(
    area: Area | None, city: str | None, places: list[Place], from_point: bool, radius_km: float
) -> list[Place]:
    located = []
    for place in places:
        distance, inside = None, True
        if area is not None and place.lat is not None and place.lng is not None:
            distance = area.distance_km(place.lat, place.lng)
            inside = area.contains(place.lat, place.lng)
            if not inside and distance > (0 if from_point else radius_km):
                continue
        located.append(
            place.model_copy(
                update={
                    "city": city if inside and not from_point else place.city,
                    "distance_km": distance if from_point or not inside else None,
                    "map_url": place.map_url or _map_url(place, city if inside else None),
                }
            )
        )
    return located


def ranked(places: list[Place], query: str, from_point: bool, enough: int, limit: int) -> list[Place]:
    def order(place: Place) -> tuple[bool, bool, int, int, float, str]:
        reachable = contacts(place)
        return (
            not reachable,
            not mentions(f"{place.name} {place.category or ''}", query),
            -reachable,
            -(place.rating_count or 0),
            place.distance_km or 0.0,
            place.name,
        )

    inside = [p for p in places if from_point or p.distance_km is None]
    direct = sorted((p for p in inside if p.matches_query), key=order)
    if len(direct) >= enough:
        return direct[:limit]
    related = sorted((p for p in inside if not p.matches_query), key=order)
    nearby = [p for p in places if not from_point and p.distance_km is not None and p.matches_query]
    return [*direct, *related, *sorted(nearby, key=lambda p: p.distance_km or 0)][:limit]
