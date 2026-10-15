import fakeredis

from picklens.domain import SearchHit
from picklens.fetch.guard import AddressPolicy
from picklens.mocks import FixtureFetchClient, StaticSearchProvider
from picklens.service.barcodes import BarcodeResolver, GtinCatalog
from picklens.service.pages import PageService
from picklens.sites.registry import get_adapter_registry

EAN = "8806096678336"


def product_page(name: str, gtin: str) -> str:
    return (
        "<!doctype html><html><head><title>" + name + "</title>"
        '<script type="application/ld+json">{"@type": "Product", "name": "' + name + '", '
        '"brand": {"@type": "Brand", "name": "LG"}, "gtin13": "' + gtin + '", '
        '"offers": {"@type": "Offer", "price": "15999", "priceCurrency": "UAH"}}</script>'
        "</head><body><h1>" + name + "</h1>" + "x" * 1000 + "</body></html>"
    )


async def public(host: str) -> list[str]:
    return ["93.184.216.34"]


class EmptyCatalog:
    async def model_for_gtin(self, gtin: str) -> tuple[str | None, str] | None:
        return None


class KnownCatalog:
    async def model_for_gtin(self, gtin: str) -> tuple[str | None, str] | None:
        return ("LG", "F2Y2NS3WE") if gtin.endswith(EAN) else None


def resolver(
    hits: list[SearchHit], pages: dict[str, str], catalog: GtinCatalog
) -> tuple[BarcodeResolver, StaticSearchProvider]:
    search = StaticSearchProvider("searxng", lambda q: hits)
    service = PageService(
        get_adapter_registry(),
        FixtureFetchClient(pages),
        fakeredis.FakeAsyncRedis(),
        policy=AddressPolicy(public),
    )
    return BarcodeResolver(catalog, [search], service), search


async def test_model_comes_from_pages_that_carry_the_same_barcode() -> None:
    hits = [
        SearchHit(url="https://shop-a.ua/p/lg", title="LG", provider="searxng"),
        SearchHit(url="https://shop-b.ua/p/drink", title="Напій", provider="searxng"),
        SearchHit(url="https://shop-c.ua/p/lg", title="LG", provider="searxng"),
    ]
    pages = {
        "https://shop-a.ua/p/lg": product_page("Пральна машина LG F2Y2NS3WE", EAN),
        "https://shop-b.ua/p/drink": product_page("Напій вітамінний Maxx BCAA 330 мл", "4820000000001"),
        "https://shop-c.ua/p/lg": product_page("Пральна машина вузька LG F2Y2NS3WE", EAN),
    }
    barcodes, search = resolver(hits, pages, EmptyCatalog())
    found = await barcodes.resolve(EAN)
    assert found is not None
    assert (found.brand, found.model) == ("LG", "F2Y2NS3WE")
    assert found.pages == 2
    assert search.queries[0] == f'"{EAN}"'


async def test_known_barcodes_come_from_the_knowledge_base_without_web_search() -> None:
    barcodes, search = resolver([], {}, KnownCatalog())
    found = await barcodes.resolve(EAN)
    assert found is not None
    assert (found.brand, found.model, found.source) == ("LG", "F2Y2NS3WE", "knowledge_base")
    assert search.queries == []


async def test_invalid_or_unknown_barcodes_resolve_to_nothing() -> None:
    barcodes, _ = resolver([], {}, EmptyCatalog())
    assert await barcodes.resolve("8806096678330") is None
    assert await barcodes.resolve(EAN) is None
