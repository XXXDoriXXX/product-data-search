import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path

import duckdb
import fakeredis
import httpx
import osmium
import pytest
from osmium.osm.mutable import Node, Way

from pds.db.session import Database
from pds.domain import SearchHit
from pds.fetch.state import RedisRateLimiter
from pds.mocks import FixtureFetchClient
from pds.places.categories import get_category_catalog as catalog
from pds.places.directory import Directory
from pds.places.geo import Geocoder
from pds.places.google import GoogleMaps
from pds.places.local_map import LocalMap
from pds.places.map_import import read_places, store
from pds.places.models import PlacesRequest
from pds.places.osm import OpenStreetMap
from pds.places.overture import get_kinds
from pds.places.overture import read_places as read_overture
from pds.places.sites import Sites
from pds.search.base import UKRAINE, Locale, ProviderUnavailable
from pds.search.budget import BudgetLedger, get_providers_config
from pds.service import places as places_service
from pds.service import web_search as web_service
from pds.service.places import PlacesService
from pds.service.web_search import WebSearchRequest, WebSearchService

CITY = {
    "lat": "49.0",
    "lon": "26.35",
    "name": "Чемерівці",
    "boundingbox": ["48.95", "49.05", "26.30", "26.40"],
    "geojson": {
        "type": "Polygon",
        "coordinates": [[[26.3, 48.95], [26.4, 48.95], [26.4, 49.05], [26.3, 49.05], [26.3, 48.95]]],
    },
}
GUY_RITCHIE = SearchHit(
    url="https://www.instagram.com/pizza_pub_ritchie/",
    title="Ресторан Guy Ritchie, Чемерівці (@pizza_pub_ritchie) - Instagram",
    snippet="Піца та бургери, 0978394980",
    provider="stub",
    rank=1,
)


class StubSearch:
    cost_per_query_usd = 0.0
    available = True

    def __init__(self, name: str, answer: Callable[[], list[SearchHit]], delay_s: float = 0) -> None:
        self.name = name
        self.asked: list[tuple[str, Locale]] = []
        self._answer = answer
        self._delay_s = delay_s

    async def search(self, query: str, limit: int = 10, locale: Locale = UKRAINE) -> list[SearchHit]:
        self.asked.append((query, locale))
        await asyncio.sleep(self._delay_s)
        return self._answer()


def refuse() -> list[SearchHit]:
    raise ProviderUnavailable("search engines refused to answer")


def web_search(db: Database, *providers: StubSearch, own: bool = False) -> WebSearchService:
    redis = fakeredis.FakeAsyncRedis()
    budget = BudgetLedger(db, get_providers_config())
    maps = OpenStreetMap([], httpx.AsyncClient(), RedisRateLimiter(redis), catalog(), redis, LocalMap(db))
    return WebSearchService(providers, budget, redis, Directory(maps) if own else None)


def service(
    db: Database, web: WebSearchService, answer: Callable[[httpx.Request], httpx.Response]
) -> PlacesService:
    redis = fakeredis.FakeAsyncRedis()
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    limiter = RedisRateLimiter(redis, prefix="maps")
    known = catalog()
    return PlacesService(
        geocoder=Geocoder("https://geo.test/search", client, limiter),
        osm=OpenStreetMap(["https://map.test/api"], client, limiter, known, redis, LocalMap(db)),
        google=GoogleMaps(None, 0.003, client),
        web=web,
        fetch=FixtureFetchClient(),
        budget=BudgetLedger(db, get_providers_config()),
        redis=redis,
        catalog=known,
    )


def maps(*elements: dict[str, object], status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "geo.test":
            return httpx.Response(200, json=[CITY] if request.url.params["q"] == "Чемерівці" else [])
        return httpx.Response(status, json={"elements": list(elements)})

    return answer


def pizzeria(number: int, lat: float) -> dict[str, object]:
    tags = {"name": f"Веста {number}", "amenity": "restaurant", "cuisine": "pizza"}
    return {"type": "node", "id": number, "lat": lat, "lon": 26.35, "tags": tags}


PIZZA = PlacesRequest(query="піца", city="Чемерівці")


async def test_map_and_web_are_joined_and_neighbours_are_marked(db: Database) -> None:
    web = web_search(db, StubSearch("stub", lambda: [GUY_RITCHIE]))
    answer = await service(db, web, maps(pizzeria(1, 49.0), pizzeria(2, 49.1))).search(PIZZA)
    assert [(p.name, p.city, p.distance_km) for p in answer.places] == [
        ("Ресторан Guy Ritchie", "Чемерівці", None),
        ("Веста 1", "Чемерівці", None),
        ("Веста 2", None, 11.12),
    ]
    assert not answer.partial
    assert answer.attribution is not None
    assert all(p.map_url for p in answer.places)


async def test_a_failed_source_leaves_the_rest_and_is_reported(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pds.places.osm.PAUSE_S", 0)
    web = web_search(db, StubSearch("stub", lambda: [GUY_RITCHIE]))
    answer = await service(db, web, maps(status=504)).search(PIZZA)
    assert [p.name for p in answer.places] == ["Ресторан Guy Ritchie"]
    assert answer.partial
    assert answer.errors == {"openstreetmap": "HTTPStatusError"}


async def test_slow_sources_do_not_hold_the_answer(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(places_service, "ANSWER_WITHIN_S", 0.5)
    web = web_search(db, StubSearch("slow", lambda: [GUY_RITCHIE], delay_s=5))
    started = time.monotonic()
    answer = await service(db, web, maps(pizzeria(1, 49.0))).search(PIZZA)
    assert time.monotonic() - started < 1.5
    assert [p.name for p in answer.places] == ["Веста 1"]
    assert answer.partial


async def test_a_complete_answer_is_reused(db: Database) -> None:
    search = service(db, web_search(db, StubSearch("stub", lambda: [GUY_RITCHIE])), maps(pizzeria(1, 49.0)))
    assert not (await search.search(PIZZA)).served_from_cache
    assert (await search.search(PIZZA)).served_from_cache


async def test_unknown_city_is_said_and_is_not_a_failure(db: Database) -> None:
    web = web_search(db, StubSearch("stub", list))
    answer = await service(db, web, maps()).search(PlacesRequest(query="піца", city="Нетакеміссто"))
    assert answer.places == []
    assert "city_not_found" in answer.errors
    assert not answer.partial


async def test_web_search_sends_the_words_unchanged_and_keeps_social_sites(db: Database) -> None:
    provider = StubSearch("stub", lambda: [GUY_RITCHIE])
    answer = await web_search(db, provider).search(
        WebSearchRequest(query="піца Чемерівці", country="PL", language="pl")
    )
    assert provider.asked == [("піца Чемерівці", Locale("PL", "pl"))]
    assert [r.url for r in answer.results] == ["https://www.instagram.com/pizza_pub_ritchie/"]
    assert not answer.partial


async def test_web_search_asks_the_next_engine_when_one_refuses(db: Database) -> None:
    web = web_search(db, StubSearch("first", refuse), StubSearch("second", lambda: [GUY_RITCHIE]))
    answer = await web.search(WebSearchRequest(query="піца Чемерівці"))
    assert len(answer.results) == 1
    assert not answer.partial


async def test_refused_web_search_is_partial_and_asked_again_next_time(db: Database) -> None:
    provider = StubSearch("stub", refuse)
    web = web_search(db, provider)
    for _ in range(2):
        answer = await web.search(WebSearchRequest(query="піца Чемерівці"))
        assert answer.partial
        assert answer.errors == {"stub": "search engines refused to answer"}
    assert len(provider.asked) == 2


async def test_unrelated_pages_do_not_pass_for_an_answer(db: Database) -> None:
    junk = SearchHit(url="https://zhihu.com/q", title="问题", snippet="", provider="stub", rank=1)
    answer = await web_search(db, StubSearch("stub", lambda: [junk])).search(
        WebSearchRequest(query="піца Калуш")
    )
    assert answer.results == []


async def test_web_search_answers_in_time(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web_service, "ANSWER_WITHIN_S", 0.3)
    started = time.monotonic()
    answer = await web_search(db, StubSearch("slow", list, delay_s=5)).search(WebSearchRequest(query="піца"))
    assert time.monotonic() - started < 1
    assert answer.partial
    assert answer.errors == {"slow": "timeout"}


def write_map(path: Path, names: list[str]) -> None:
    with osmium.SimpleWriter(str(path)) as writer:
        for number, name in enumerate(names, 1):
            tags = {"name": name, "amenity": "restaurant", "cuisine": "pizza"}
            writer.add_node(Node(id=number, location=(26.35, 49.0), tags=tags))
        writer.add_node(Node(id=900, location=(26.36, 49.01), tags={}))
        writer.add_node(Node(id=901, location=(26.37, 49.02), tags={"name": "Дерево", "natural": "tree"}))
        writer.add_way(Way(id=5, nodes=[900, 901, 900], tags={"name": "Піцерія Двір", "amenity": "cafe"}))


async def test_own_map_copy_answers_without_the_public_server(db: Database, tmp_path: Path) -> None:
    write_map(tmp_path / "a.osm.pbf", ["Веста"])
    assert await store(db, "UA", "openstreetmap", read_places(tmp_path / "a.osm.pbf")) == 2
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        return httpx.Response(200, json=[CITY])

    found = await service(db, web_search(db, StubSearch("stub", list)), answer).search(PIZZA)
    assert {(p.name, p.lat) for p in found.places} == {("Веста", 49.0), ("Піцерія Двір", 49.01)}
    assert asked == ["geo.test"]


async def test_a_busy_geocoder_is_replaced_by_the_own_map(db: Database, tmp_path: Path) -> None:
    path = tmp_path / "towns.osm.pbf"
    with osmium.SimpleWriter(str(path)) as writer:
        towns = [("village", 40.0, "9"), ("town", 49.0, "5 000"), ("suburb", 45.0, "99999")]
        for number, (kind, lat, people) in enumerate(towns, 1):
            tags = {"name": "Чемерівці", "place": kind, "population": people}
            writer.add_node(Node(id=number, location=(26.35, lat), tags=tags))
        writer.add_node(
            Node(id=9, location=(26.35, 49.0), tags={"name": "Веста", "amenity": "cafe", "cuisine": "pizza"})
        )
    assert await store(db, "UA", "openstreetmap", read_places(path)) == 3
    web = web_search(db, StubSearch("stub", list))
    answer = await service(db, web, lambda _: httpx.Response(429)).search(PIZZA)
    assert [(p.name, p.city) for p in answer.places] == [("Веста", "Чемерівці")]
    assert answer.partial
    assert "geocoder" in answer.errors


async def test_a_broken_download_does_not_replace_a_good_map(db: Database, tmp_path: Path) -> None:
    write_map(tmp_path / "full.osm.pbf", [f"Веста {i}" for i in range(9)])
    write_map(tmp_path / "short.osm.pbf", ["Веста"])
    await store(db, "UA", "openstreetmap", read_places(tmp_path / "full.osm.pbf"))
    with pytest.raises(ValueError, match="instead of 10"):
        await store(db, "UA", "openstreetmap", read_places(tmp_path / "short.osm.pbf"))
    kept = await LocalMap(db).elements("UA", ["вест"], [], (48.9, 26.3, 49.1, 26.4))
    assert len(json.loads(json.dumps(kept))["elements"]) == 9


KALUSH = (48.9, 24.2, 49.1, 24.5)
OVERTURE_COLUMNS = """
id varchar, names struct("primary" varchar), confidence double, operating_status varchar,
taxonomy struct("primary" varchar, hierarchy varchar[], alternates varchar[]), phones varchar[],
websites varchar[], socials varchar[], bbox struct(xmin double, ymin double),
addresses struct(freeform varchar, locality varchar, country varchar)[]
"""


def overture_file(path: Path) -> str:
    rows = [
        ("Піца Хата", "polish_restaurant", ["restaurant"], ["pizza_restaurant"], "UA", 0.9, None),
        ("Закрита піцерія", "pizza_restaurant", ["restaurant"], None, "UA", 0.9, "permanently_closed"),
        ("Сумнівна піца", "pizza_restaurant", ["restaurant"], None, "UA", 0.1, None),
        ("Pizza Obca", "pizza_restaurant", ["restaurant"], None, "PL", 0.9, None),
    ]
    with duckdb.connect() as writer:
        writer.execute(f"create table places ({OVERTURE_COLUMNS})")
        for number, (name, kind, above, others, country, confidence, status) in enumerate(rows):
            values = [
                str(number),
                {"primary": name},
                confidence,
                status,
                {"primary": kind, "hierarchy": above, "alternates": others},
                ["+380501112233"],
                None,
                ["https://www.facebook.com/77"],
                {"xmin": 24.37, "ymin": 49.01},
                [{"freeform": "вул. Хіміків, 5", "locality": "Калуш", "country": country}],
            ]
            writer.execute("insert into places values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
        writer.execute(f"copy places to '{path}' (format parquet)")
    return str(path)


async def fill_kalush(db: Database, tmp_path: Path) -> None:
    path = tmp_path / "town.osm.pbf"
    with osmium.SimpleWriter(str(path)) as writer:
        writer.add_node(Node(id=1, location=(24.37, 49.01), tags={"name": "Калуш", "place": "town"}))
        writer.add_node(Node(id=2, location=(24.37, 49.01), tags={"name": "Без сайту", "cuisine": "pizza"}))
    await store(db, "UA", "openstreetmap", read_places(path))
    kinds = get_kinds(Path("data/overture_kinds.yaml"), catalog())
    places = read_overture(overture_file(tmp_path / "o.parquet"), "UA", KALUSH, kinds)
    assert await store(db, "UA", "overture", places) == 1


async def test_overture_places_join_the_map_with_their_contacts(db: Database, tmp_path: Path) -> None:
    await fill_kalush(db, tmp_path)
    web = web_search(db, StubSearch("stub", list))
    request = PlacesRequest(query="піца", city="Калуш")
    [found] = (await service(db, web, lambda _: httpx.Response(429)).search(request)).places
    assert (found.name, found.phone, found.address) == ("Піца Хата", "+380501112233", "вул. Хіміків, 5")
    assert (found.facebook, found.website) == ("https://www.facebook.com/77", None)
    assert found.source == "overture"


async def test_refreshing_one_source_keeps_the_other(db: Database, tmp_path: Path) -> None:
    await fill_kalush(db, tmp_path)
    write_map(tmp_path / "again.osm.pbf", ["Веста", "Мрія"])
    await store(db, "UA", "openstreetmap", read_places(tmp_path / "again.osm.pbf"))
    kept = await LocalMap(db).elements("UA", ["хата"], [], KALUSH)
    assert [element["type"] for element in kept["elements"]] == ["overture"]


@pytest.mark.parametrize("query", ["піца Калуш", "Калуш піца"])
async def test_refused_web_search_answers_from_own_places(db: Database, tmp_path: Path, query: str) -> None:
    await fill_kalush(db, tmp_path)
    answer = await web_search(db, StubSearch("stub", refuse), own=True).search(WebSearchRequest(query=query))
    assert [(r.url, r.title) for r in answer.results] == [("https://www.facebook.com/77", "Піца Хата")]
    assert "+380501112233" in answer.results[0].snippet
    assert answer.partial


async def test_own_places_do_not_change_a_good_answer(db: Database, tmp_path: Path) -> None:
    await fill_kalush(db, tmp_path)
    good = SearchHit(url="https://a.ua/", title="Піца Калуш", snippet="", provider="stub", rank=1)
    answer = await web_search(db, StubSearch("stub", lambda: [good]), own=True).search(
        WebSearchRequest(query="піца Калуш")
    )
    assert [r.url for r in answer.results] == ["https://a.ua/"]
    assert not answer.partial


async def test_an_older_answer_is_better_than_none(db: Database) -> None:
    provider = StubSearch("stub", lambda: [GUY_RITCHIE])
    web = web_search(db, provider)
    request = WebSearchRequest(query="піца Чемерівці")
    await web.search(request)
    for key in await web._redis.keys("websearch:*"):
        await web._redis.delete(key)
    provider._answer = refuse
    answer = await web.search(request)
    assert [r.url for r in answer.results] == [GUY_RITCHIE.url]
    assert answer.partial


async def test_limited_engine_is_asked_only_when_free_ones_refuse(db: Database) -> None:
    free, limited = StubSearch("stub", lambda: [GUY_RITCHIE]), StubSearch("brightdata", lambda: [GUY_RITCHIE])
    web = web_search(db, free, limited)
    await web.search(WebSearchRequest(query="піца Чемерівці"))
    assert limited.asked == []
    free._answer = refuse
    answer = await web.search(WebSearchRequest(query="Ritchie Чемерівці"))
    assert [r.url for r in answer.results] == [GUY_RITCHIE.url]
    assert not answer.partial


async def test_limited_engine_is_spared_when_own_places_are_enough(
    db: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await fill_kalush(db, tmp_path)
    limited = StubSearch("brightdata", lambda: [GUY_RITCHIE])
    web = web_search(db, StubSearch("stub", refuse), limited, own=True)
    monkeypatch.setattr(web_service, "ENOUGH_OWN_PLACES", 1)
    await web.search(WebSearchRequest(query="піца Калуш"))
    assert limited.asked == []
    monkeypatch.setattr(web_service, "ENOUGH_OWN_PLACES", 2)
    await web.search(WebSearchRequest(query="піца Калуш"))
    assert len(limited.asked) == 1


async def test_slow_free_engine_leaves_time_for_the_limited_one(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(web_service, "ANSWER_WITHIN_S", 0.6)
    monkeypatch.setattr(web_service, "LIMITED_ENGINE_NEEDS_S", 0.4)
    limited = StubSearch("brightdata", lambda: [GUY_RITCHIE], delay_s=0.1)
    answer = await web_search(db, StubSearch("slow", list, delay_s=5), limited).search(
        WebSearchRequest(query="Guy Ritchie")
    )
    assert [r.url for r in answer.results] == [GUY_RITCHIE.url]


async def test_late_answer_is_paid_once_and_kept_for_the_next_request(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(web_service, "ANSWER_WITHIN_S", 0.1)
    monkeypatch.setattr(web_service, "LIMITED_ENGINE_NEEDS_S", 0.05)
    limited = StubSearch("brightdata", lambda: [GUY_RITCHIE], delay_s=0.4)
    web = web_search(db, StubSearch("stub", refuse), limited)
    request = WebSearchRequest(query="новини Львів")
    answers = await asyncio.gather(web.search(request), web.search(request))
    assert [answer.partial for answer in answers] == [True, True]
    await asyncio.sleep(0.5)
    later = await web.search(request)
    assert [r.url for r in later.results] == [GUY_RITCHIE.url]
    assert not later.partial
    assert len(limited.asked) == 1


async def test_a_dead_site_is_not_given_and_an_unsure_one_stays(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def exists(host: str) -> bool:
        if host == "unsure.test":
            raise OSError("name server is busy")
        return host != "dead.test"

    monkeypatch.setattr("pds.places.sites._exists", exists)
    urls = ["https://dead.test/a", "https://live.test/", "https://unsure.test/", "http://[broken"]
    assert await Sites(fakeredis.FakeAsyncRedis()).dead(urls) == {"https://dead.test/a"}
    tags = {"name": "Веста", "amenity": "restaurant", "cuisine": "pizza", "website": "https://dead.test/a"}
    spot = {"type": "node", "id": 1, "lat": 49.0, "lon": 26.35, "tags": tags}
    answer = await service(db, web_search(db, StubSearch("stub", list)), maps(spot)).search(PIZZA)
    assert [(p.name, p.website) for p in answer.places] == [("Веста", None)]


async def test_web_search_leaves_out_pages_about_other_towns(db: Database, tmp_path: Path) -> None:
    await fill_kalush(db, tmp_path)
    kyiv = SearchHit(url="https://kyiv.test", title="Піца Київ, меню", snippet="", provider="stub", rank=1)
    local = SearchHit(url="https://k.test", title="Піца в Калуші, меню", snippet="", provider="stub", rank=2)
    web = web_search(db, StubSearch("stub", lambda: [kyiv, local]), own=True)
    answer = await web.search(WebSearchRequest(query="піца Калуш меню"))
    assert [r.url for r in answer.results] == ["https://k.test"]


async def test_a_resort_unknown_as_a_town_is_still_found(db: Database) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host != "geo.test":
            return httpx.Response(200, json={"elements": []})
        peak = {**CITY, "name": "Буковель", "category": "natural"}
        resort = {**CITY, "name": "Буковель", "category": "place", "address": {"state": "Прикарпаття"}}
        towns_only = "featureType" in request.url.params
        return httpx.Response(200, json=[] if towns_only else [peak, resort])

    web = web_search(db, StubSearch("stub", list))
    found = (await service(db, web, answer).search(PlacesRequest(query="готель", city="Буковель"))).city_found
    assert found is not None
    assert (found.name, found.region) == ("Буковель", "Прикарпаття")


async def test_an_answer_for_one_town_is_not_given_for_another(db: Database) -> None:
    pages = [
        SearchHit(url=f"https://{n}.test", title=f"Піца {town}", snippet="", provider="stub", rank=n)
        for n, town in enumerate(("Калуш", "Львів"))
    ]
    web = web_search(db, StubSearch("stub", lambda: pages))
    for page, town in zip(pages, ("Калуш", "Львів"), strict=True):
        found, _ = await web.hits("піца", UKRAINE, 2, cities=[town])
        assert [hit.url for hit in found] == [page.url]
