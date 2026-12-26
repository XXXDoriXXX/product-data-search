import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from pds.domain import SearchHit
from pds.extract.businesses import BusinessData, local_businesses
from pds.extract.structured import parse_html
from pds.places.categories import Category
from pds.places.geo import Area
from pds.places.models import Place
from pds.places.words import mentions, mentions_city
from pds.registry import domain_of

SOURCE = "web"
SOCIAL_SITES = ("instagram", "facebook")
NOT_A_PROFILE = frozenset(
    {
        *("p", "reel", "reels", "explore", "stories", "tv", "groups", "events", "watch", "photo", "photos"),
        *("story.php", "permalink.php", "sharer", "share", "hashtag", "marketplace", "login", "pages"),
    }
)
HANDLE_RE = re.compile(r"\s*\(@[^)]*\).*$")
SITE_NAME_RE = re.compile(r"\s*[•|\-–—]?\s*(?:instagram|facebook)\b.*$", re.I)
TITLE_PARTS_RE = re.compile(r"\s*[|,•·]\s*|\s+[-–—]\s+")
PHONE_RE = re.compile(
    r"(?<![\d/])(?:\+\d{1,3}[\s\-()]*(?:\d[\s\-()]*){8,10}|0\d{2}[\s\-()]*(?:\d[\s\-]*){7})(?!\d)"
)
STREET_RE = re.compile(
    r"(?:\b(?:вул|просп|бульв|пл|пров|ул|ul|al)\.|\b(?:вулиця|проспект|площа|бульвар|провулок|улица|ulica)\b)"
    r"\s*[^,|\"\n]{2,40}?,?\s*\d+\s?[а-яіa-z]?\b",
    re.I,
)
MAX_PAGES = 6


def social_profile(url: str) -> tuple[str, str] | None:
    site = domain_of(url).removesuffix(".com")
    segments = [part for part in urlsplit(url).path.split("/") if part]
    if site not in SOCIAL_SITES or not segments or segments[0].lower() in NOT_A_PROFILE:
        return None
    if segments[0] == "people" and len(segments) >= 3:
        return site, f"https://www.{site}.com/{'/'.join(segments[:3])}/"
    return site, f"https://www.{site}.com/{segments[0]}/"


def profile_name(title: str, cities: list[str]) -> str | None:
    plain = SITE_NAME_RE.sub("", HANDLE_RE.sub("", title))
    parts = [part.strip(" .…\"'") for part in TITLE_PARTS_RE.split(plain)]
    return next((p for p in parts if len(p) > 1 and not any(mentions(c, p) for c in cities)), None)


def _phone(text: str) -> str | None:
    found = PHONE_RE.search(text)
    return found.group(0).strip(" -()") if found else None


def _relation(text: str, query: str, wanted: Sequence[Category], related: Sequence[Category]) -> bool | None:
    if mentions(text, query) or any(mentions(text, name) for c in wanted for name in c.all_names()):
        return True
    named = any(mentions(text, name) for c in related for name in c.all_names())
    return False if named else None


class WebPlaces:
    def __init__(
        self, query: str, cities: list[str], wanted: Sequence[Category], related: Sequence[Category]
    ) -> None:
        self._query = query
        self._cities = cities
        self._wanted = wanted
        self._related = related

    def profiles(self, hits: Sequence[SearchHit]) -> list[Place]:
        places: dict[str, Place] = {}
        for hit in hits:
            profile = social_profile(hit.url)
            text = f"{hit.title} {hit.snippet}"
            if profile is None or not mentions_city(text, self._cities):
                continue
            site, address = profile
            name = profile_name(hit.title, self._cities)
            matches = _relation(text, self._query, self._wanted, self._related)
            if name is None or matches is None or address in places:
                continue
            street = STREET_RE.search(hit.snippet)
            places[address] = Place(
                name=name,
                address=street.group(0) if street else None,
                phone=_phone(hit.snippet),
                instagram=address if site == "instagram" else None,
                facebook=address if site == "facebook" else None,
                matches_query=matches,
                source=SOURCE,
                source_urls=[address],
            )
        return list(places.values())

    def pages(self, hits: Sequence[SearchHit]) -> list[SearchHit]:
        by_site: dict[str, int] = {}
        chosen = []
        for hit in hits:
            site = domain_of(hit.url)
            if site.removesuffix(".com") in SOCIAL_SITES or not mentions_city(
                f"{hit.title} {hit.snippet}", self._cities
            ):
                continue
            by_site[site] = by_site.get(site, 0) + 1
            if by_site[site] <= 2:
                chosen.append(hit)
        return chosen[:MAX_PAGES]

    def on_page(self, hit: SearchHit, body: str, area: Area | None) -> list[Place]:
        tree = parse_html(body)
        if tree is None:
            return []
        found = [self._place(hit, business, area) for business in local_businesses(tree)]
        return [place for place in found if place is not None]

    def _place(self, hit: SearchHit, business: BusinessData, area: Area | None) -> Place | None:
        located = business.lat is not None and business.lng is not None
        address = f"{business.street or ''}, {business.city or ''}"
        text = f"{business.name} {' '.join(business.kinds)}"
        if mentions(hit.title, business.name):
            text = f"{text} {hit.title}"
        if business.general and not mentions_city(address, self._cities):
            return None
        nearest_text = f"{address} {business.name}" + ("" if business.city else f" {hit.title}")
        if not located and not mentions_city(nearest_text, self._cities):
            return None
        if not any((business.phone, business.street, located)):
            return None
        matches = _relation(text, self._query, self._wanted, self._related)
        if matches is None:
            return None
        links = [business.url, *business.links]
        profiles = dict(filter(None, (social_profile(link) for link in links if link)))
        outside = [
            link for link in links if link and link.startswith("http") and social_profile(link) is None
        ]
        own = [link for link in outside if domain_of(link) != domain_of(hit.url)]
        if not own and urlsplit(hit.url).path in ("", "/"):
            own = [hit.url]
        return Place(
            name=business.name,
            address=business.street,
            city=business.city if area is None else None,
            lat=business.lat,
            lng=business.lng,
            phone=business.phone,
            website=own[0] if own else None,
            instagram=profiles.get("instagram"),
            facebook=profiles.get("facebook"),
            rating=business.rating,
            rating_count=business.rating_count,
            opening_hours=business.opening_hours,
            matches_query=matches,
            source=SOURCE,
            source_urls=[hit.url],
        )
