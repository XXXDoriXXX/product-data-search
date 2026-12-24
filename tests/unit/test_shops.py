from datetime import UTC, datetime
from urllib.parse import urlsplit

import fakeredis

from pds.domain import FetchRequest, FetchResult
from pds.registry import get_domain_registry
from pds.service.shops import Shop, ShopSearch, get_shops

RESULTS = (
    "<html><body>"
    '<div><a href="/a">Чайник Bosch TWK3A011</a><b>1 299 грн</b></div>'
    '<div><a href="/b">Чайник Tefal KO1501</a><b>800 грн</b></div>'
    "</body></html>"
)
SHOPS = [
    Shop(domain="good.ua", search="https://good.ua/search?q={query}"),
    Shop(domain="refusing.ua", search="https://refusing.ua/?s={query}"),
]


class Shops:
    def __init__(self) -> None:
        self.requests: list[FetchRequest] = []

    async def fetch(self, request: FetchRequest) -> FetchResult:
        self.requests.append(request)
        refused = urlsplit(request.url).hostname == "refusing.ua"
        return FetchResult(
            url=request.url,
            final_url=request.url,
            status=403 if refused else 200,
            body="" if refused else RESULTS,
            level=1,
            fetched_at=datetime.now(UTC),
            blocked=refused,
            block_reason="http_403" if refused else None,
        )

    async def close(self) -> None:
        return None


async def test_shops_are_searched_and_a_refusing_one_is_left_alone(redis: fakeredis.FakeAsyncRedis) -> None:
    web = Shops()
    search = ShopSearch(SHOPS, web, redis)
    good, refused = await search.search("чайник bosch")
    assert [(item.title, str(item.price), item.shop) for item in good.listings] == [
        ("Чайник Bosch TWK3A011", "1299", "good.ua"),
        ("Чайник Tefal KO1501", "800", "good.ua"),
    ]
    assert refused.error == "http_403"
    assert web.requests[0].url.endswith("%D1%87%D0%B0%D0%B9%D0%BD%D0%B8%D0%BA%20bosch")
    assert {request.max_level for request in web.requests} == {1}

    again = await search.search("чайник tefal")
    assert again[1].error == "paused after a refusal"
    assert len(web.requests) == 3


def test_the_shop_list_is_valid_and_does_not_repeat_configured_sites() -> None:
    shops = get_shops()
    domains = [shop.domain for shop in shops]
    assert len(domains) == len(set(domains)) > 100
    assert all(shop.search.startswith("https://") and "{query}" in shop.search for shop in shops)
    assert not [d for d in domains if get_domain_registry().get(d) is not None]


async def test_one_broken_shop_does_not_break_the_search(redis: fakeredis.FakeAsyncRedis) -> None:
    class Broken(Shops):
        async def fetch(self, request: FetchRequest) -> FetchResult:
            if urlsplit(request.url).hostname == "refusing.ua":
                raise RuntimeError("unexpected")
            return await super().fetch(request)

    good, broken = await ShopSearch(SHOPS, Broken(), redis).search("чайник bosch")
    assert len(good.listings) == 2
    assert (broken.listings, broken.error) == ([], "failed")
