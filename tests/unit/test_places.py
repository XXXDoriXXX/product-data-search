import subprocess
import sys
import time
from pathlib import Path

import pytest

from pds.domain import SearchHit
from pds.extract.businesses import local_businesses
from pds.extract.structured import parse_html
from pds.places.categories import CategoryCatalog, get_category_catalog
from pds.places.directory import splits
from pds.places.geo import Area, parse_area, parse_areas
from pds.places.google import parse_maps
from pds.places.merge import merge, place_in, ranked
from pds.places.models import Place, PlacesRequest
from pds.places.osm import parse_overpass
from pds.places.overture import get_kinds
from pds.places.streets import Streets
from pds.places.web import WebPlaces, profile_name, social_profile
from pds.places.words import mentions, mentions_city

CITY = Area(
    lat=49.0,
    lng=26.35,
    radius_km=5,
    name="Чемерівці",
    names=["Чемерівці"],
    rings=[[(26.3, 48.95), (26.4, 48.95), (26.4, 49.05), (26.3, 49.05)]],
)


@pytest.fixture(scope="module")
def catalog() -> CategoryCatalog:
    return get_category_catalog()


@pytest.mark.parametrize(
    ("query", "tags"),
    [
        ("піца", {"amenity": "restaurant", "cuisine": "italian;pizza"}),
        ("pizzeria", {"amenity": "fast_food", "cuisine": "pizza"}),
        ("шиномонтаж", {"shop": "tyres"}),
        ("перукарня", {"shop": "hairdresser"}),
        ("готель", {"tourism": "hotel"}),
        ("fryzjer", {"shop": "hairdresser"}),
        ("аптека", {"amenity": "pharmacy"}),
        ("юрист", {"office": "lawyer"}),
        ("школа", {"amenity": "school"}),
    ],
)
def test_words_people_use_lead_to_map_categories(
    catalog: CategoryCatalog, query: str, tags: dict[str, str]
) -> None:
    assert any(category.describes(tags) for category in catalog.matching(query))


def test_another_kind_of_place_does_not_fit(catalog: CategoryCatalog) -> None:
    sushi = {"amenity": "restaurant", "cuisine": "sushi"}
    assert not any(category.describes(sushi) for category in catalog.matching("піца"))


def test_word_forms_and_regions() -> None:
    assert mentions("Доставка піци", "піца")
    assert not mentions("Піщана", "піца")
    assert mentions_city("Кафе в Чемерівцях", ["Чемерівці"])
    assert not mentions_city("Гусятин, Чемеровецький район", ["Чемерівці"])


def test_map_places_keep_contacts_and_unknown_fields_are_null(catalog: CategoryCatalog) -> None:
    tags = {"name": "Мрія", "amenity": "restaurant", "cuisine": "pizza", "contact:phone": "+380 1; +380 2"}
    payload = {"elements": [{"type": "node", "id": 7, "lat": 49.0, "lon": 26.35, "tags": tags}]}
    [place] = parse_overpass(payload, catalog, "піца", catalog.matching("піца"), "uk")
    assert (place.name, place.phone, place.website, place.rating) == ("Мрія", "+380 1", None, None)
    assert place.matches_query
    assert place.source_urls == ["https://www.openstreetmap.org/node/7"]


def test_city_outline_decides_what_is_inside() -> None:
    area = parse_area(
        {
            "lat": "49.0",
            "lon": "26.35",
            "name": "Чемерівці",
            "boundingbox": ["48.95", "49.05", "26.30", "26.40"],
            "geojson": {
                "type": "Polygon",
                "coordinates": [[[26.3, 48.95], [26.4, 48.95], [26.4, 49.05], [26.3, 49.05], [26.3, 48.95]]],
            },
        }
    )
    assert area.contains(49.0, 26.35)
    assert not area.contains(49.2, 26.35)
    assert area.distance_km(49.1, 26.35) == pytest.approx(11.1, abs=0.1)


def place(name: str, **values: object) -> Place:
    return Place.model_validate({"name": name, "source": "openstreetmap", **values})


def test_neighbours_come_only_when_the_city_has_few_places() -> None:
    inside = [place(f"Піца {i}", lat=49.0, lng=26.35, phone="1") for i in range(5)]
    outside = place("Сусід", lat=49.1, lng=26.35)
    far = place("Далеко", lat=49.9, lng=26.35)
    few = ranked(place_in(CITY, "Чемерівці", [inside[0], outside, far], False, 25), "піца", False, 5, 20)
    assert [(p.name, p.city, p.distance_km is None) for p in few] == [
        ("Піца 0", "Чемерівці", True),
        ("Сусід", None, False),
    ]
    many = ranked(place_in(CITY, "Чемерівці", [*inside, outside], False, 25), "піца", False, 5, 20)
    assert "Сусід" not in [p.name for p in many]


def test_related_places_go_after_exact_ones() -> None:
    cafe = place("Кафе", phone="1", website="https://a.ua", matches_query=False)
    pizza = place("Піцерія")
    assert [p.name for p in ranked([cafe, pizza], "піца", False, 5, 20)] == ["Піцерія", "Кафе"]


def test_the_same_place_from_two_sources_becomes_one() -> None:
    known = place("Готель “Good Rest”", phone="+380 68 266 0404", lat=49.0, lng=26.35)
    found = place("Good Rest", instagram="https://www.instagram.com/goodrest/", source="web")
    [one] = merge([known, found], frozenset({"готель"}))
    assert one.phone == "+380 68 266 0404"
    assert one.instagram == "https://www.instagram.com/goodrest/"


def test_joining_thousands_of_places_is_quick() -> None:
    places = [place(f"Кафе {i}", lat=49.0, lng=26.35, phone=f"+38050{i:07}") for i in range(4000)]
    started = time.monotonic()
    assert len(merge([*places, *places], frozenset({"кафе"}))) == 4000
    assert time.monotonic() - started < 3


def test_every_overture_kind_leads_to_a_known_category(catalog: CategoryCatalog) -> None:
    kinds = get_kinds(Path("data/overture_kinds.yaml"), catalog)
    assert kinds.tags(["pizza_restaurant", "restaurant"], None) == {
        "amenity": "restaurant",
        "cuisine": "pizza",
    }
    assert kinds.tags(["polish_restaurant", "restaurant"], ["tire_dealer_and_repair"]) == {
        "amenity": "restaurant",
        "shop": "tyres",
    }
    assert kinds.tags(["mountain"], None) == {}


def test_city_and_subject_are_told_apart() -> None:
    assert splits("піца Кривий Ріг")[:2] == [("Кривий Ріг", "піца"), ("піца Кривий", "Ріг")]
    assert ("Калуш", "ремонт годинників") in splits("Калуш ремонт годинників")
    assert splits("Калуш") == []


def test_branches_of_a_chain_stay_separate() -> None:
    branches = [place("Мрія", lat=49.0, lng=26.35), place("Мрія", lat=49.02, lng=26.35)]
    assert len(merge(branches, frozenset())) == 2


def test_nameless_street_signs_are_not_merged_by_the_kind_of_place() -> None:
    signs = [place("Шиномонтаж", address="вул. А, 1"), place("Шиномонтаж", address="вул. Б, 2")]
    assert len(merge(signs, frozenset({"шиномонтаж"}))) == 2


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Pride Cafe | Чемерівці (@pridecafe.ua) - Instagram", "Pride Cafe"),
        (
            "Ресторан сучасної кухні Guy Ritchie, Чемерівці (@pizza_pub_ritchie) • Instagram photos",
            "Ресторан сучасної кухні Guy Ritchie",
        ),
        ("Чемерівці (@chemerivtsi) • Instagram", None),
    ],
)
def test_venue_name_is_never_the_city(title: str, name: str | None) -> None:
    assert profile_name(title, ["Чемерівці"]) == name


def test_only_profiles_are_taken_from_social_sites() -> None:
    assert social_profile("https://www.instagram.com/pridecafe.ua/?hl=uk") == (
        "instagram",
        "https://www.instagram.com/pridecafe.ua/",
    )
    assert social_profile("https://www.instagram.com/p/Cx1/") is None
    assert social_profile("https://www.facebook.com/groups/123/") is None
    assert social_profile("https://pridecafe.ua/") is None


def web(catalog: CategoryCatalog) -> WebPlaces:
    wanted = catalog.matching("піца")
    return WebPlaces("піца", ["Чемерівці"], wanted, catalog.related(wanted))


def hit(url: str, title: str, snippet: str = "") -> SearchHit:
    return SearchHit(url=url, title=title, snippet=snippet, provider="searxng", rank=1)


def test_venue_known_only_by_its_instagram_is_found(catalog: CategoryCatalog) -> None:
    hits = [
        hit(
            "https://www.instagram.com/pizza_pub_ritchie/",
            "Ресторан Guy Ritchie, Чемерівці (@pizza_pub_ritchie) - Instagram",
            "Піца, бургери. вул. Героїв Майдану 6а, 0978394980",
        ),
        hit("https://www.instagram.com/other/", "Піца Львів (@other) - Instagram", "Доставка піци"),
    ]
    [found] = web(catalog).profiles(hits)
    assert found.name == "Ресторан Guy Ritchie"
    assert found.phone == "0978394980"
    assert found.address == "вул. Героїв Майдану 6а"


def test_directory_page_gives_the_business_but_not_the_directory_itself(catalog: CategoryCatalog) -> None:
    body = """<script type="application/ld+json">[
      {"@type": "Organization", "name": "Довідник", "telephone": "0800"},
      {"@type": "Restaurant", "name": "Піцерія Веста", "telephone": "+380971112233",
       "address": {"addressLocality": "Чемерівці", "streetAddress": "вул. Центральна, 1"}},
      {"@type": "Restaurant", "name": "Піцерія Інша", "telephone": "+380971112234",
       "address": {"addressLocality": "Гусятин"}}]</script>"""
    source = hit("https://dovidnyk.ua/chemerivtsi/pizza", "Піца Чемерівці")
    [found] = web(catalog).on_page(source, body, CITY)
    assert (found.name, found.address, found.phone) == (
        "Піцерія Веста",
        "вул. Центральна, 1",
        "+380971112233",
    )
    assert found.website is None


def test_opening_hours_and_rating_are_read_from_a_page() -> None:
    tree = parse_html(
        """<script type="application/ld+json">{"@type": "HairSalon", "name": "Краса",
        "aggregateRating": {"ratingValue": "4.7", "reviewCount": "31"}, "openingHoursSpecification":
        [{"dayOfWeek": ["Monday", "Tuesday"], "opens": "09:00", "closes": "18:00"}]}</script>"""
    )
    assert tree is not None
    [business] = local_businesses(tree)
    assert (business.rating, business.rating_count) == (4.7, 31)
    assert business.opening_hours == "Mo,Tu 09:00-18:00"


def test_google_places_without_a_name_are_dropped() -> None:
    found = parse_maps(
        {"places": [{"title": "Веста", "rating": 4.5, "ratingCount": 10, "cid": "5"}, {"cid": "6"}]}
    )
    assert [(p.name, p.rating, p.rating_count, p.phone) for p in found] == [("Веста", 4.5, 10, None)]
    assert found[0].map_url == "https://www.google.com/maps?cid=5"


@pytest.mark.parametrize("where", [{}, {"lat": 49.0}, {"city": "Калуш", "lng": 24.0}])
def test_a_place_to_search_in_is_required(where: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="lat"):
        PlacesRequest.model_validate({"query": "піца", **where})


def test_the_api_does_not_load_the_map_import_library() -> None:
    code = "import sys, pds.api.main; sys.exit('duckdb' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


@pytest.mark.parametrize(
    ("written", "ukrainian"),
    [
        ("Heroiv Square, 6", "площа Героїв, 6"),
        ("Vulytsya Khimikiv", "вулиця Хіміків"),
        ("Bohdana Khmel'nyts'koho St, 31", "вулиця Богдана Хмельницького, 31"),
        ("6 Lvivska street", "Львівська вулиця, 6"),
        ("ТЦ, Lvivska St, 2", "ТЦ, Львівська вулиця, 2"),
        ("Unknown St, 1", "Unknown St, 1"),
        ("вул. Хіміків, 5", "вул. Хіміків, 5"),
        ("Ukraine", None),
    ],
)
def test_streets_come_back_in_ukrainian(written: str, ukrainian: str | None) -> None:
    names = ["площа Героїв", "вулиця Хіміків", "вулиця Богдана Хмельницького", "Львівська вулиця"]
    assert Streets((name, 1) for name in names).in_ukrainian(written) == ukrainian


def test_towns_of_the_same_name_are_told_by_region() -> None:
    town = {"lat": "49", "lon": "23", "boundingbox": ["48", "50", "22", "24"], "name": "Городок"}
    regions = ["Львівська область", "Хмельницька область", "Хмельницька область", "Львівська область"]
    area = parse_areas([{**town, "address": {"state": region}} for region in regions])
    assert area is not None
    assert (area.region, area.other_regions) == ("Львівська область", ["Хмельницька область"])


@pytest.mark.parametrize(
    ("tags", "fits"),
    [
        ({"shop": "tyres"}, True),
        ({"shop": "car_repair", "service:vehicle:tyres": "yes"}, True),
        ({"shop": "car_repair", "service": "repair;tyres"}, True),
        ({"shop": "car_repair"}, False),
        ({"shop": "car_parts"}, False),
        ({"amenity": "car_wash"}, False),
    ],
)
def test_tyre_service_is_not_any_garage(catalog: CategoryCatalog, tags: dict[str, str], fits: bool) -> None:
    assert any(category.describes(tags) for category in catalog.matching("шиномонтаж")) == fits
