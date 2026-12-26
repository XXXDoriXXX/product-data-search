import fakeredis
from tests.unit.test_pages import fake_resolver

from pds.domain import FetchRequest, FetchResult
from pds.extract.menu_images import menu_images
from pds.extract.ocr import text_with_columns
from pds.extract.structured import parse_html
from pds.fetch.guard import AddressPolicy
from pds.mocks import FixtureFetchClient
from pds.service.pages import PageRequest, PageService
from pds.sites.registry import get_adapter_registry

URL = "https://shop.ua/"
MENU = "".join(
    f"<div><h3>Піца {name}</h3><b>{price} грн</b></div>"
    for name, price in (("Маргарита", 189), ("Папероні", 229), ("Гавайська", 209))
)
FLIPBOOK = """<html lang="uk"><body><div id="book"></div><script>
var pages = [{src: 'images/catalog/01.jpg', thumb: 'images/catalog/01.jpg', title: 'ПІЦА'},
{src: 'images/catalog/02.jpg', thumb: 'images/catalog/02.jpg', title: 'СУПИ'}];</script></body></html>"""
PICTURES = {
    "https://shop.ua/images/catalog/01.jpg": "МАРГАРИТА\t165,00\nСАЛЯМІ\t195,00",
    "https://shop.ua/images/catalog/02.jpg": "БОРЩ\t120,00",
}


class ScriptedSite(FixtureFetchClient):
    def __init__(self, raw: str, rendered: str, pictures: dict[str, str]) -> None:
        super().__init__({URL: raw, **pictures})
        self._rendered = rendered

    async def fetch(self, request: FetchRequest) -> FetchResult:
        page = await super().fetch(request)
        return page.model_copy(update={"body": self._rendered}) if request.run_scripts else page


def service(fetch: FixtureFetchClient) -> PageService:
    return PageService(
        get_adapter_registry(), fetch, fakeredis.FakeAsyncRedis(), policy=AddressPolicy(fake_resolver)
    )


async def test_prices_are_read_only_when_asked() -> None:
    pages = service(FixtureFetchClient({URL: f"<html><body>{MENU}</body></html>"}))
    assert (await pages.open(PageRequest(url=URL))).prices == []
    asked = await pages.open(PageRequest(url=URL, prices=True))
    assert [row.name for row in asked.prices] == ["Піца Маргарита", "Піца Папероні", "Піца Гавайська"]


async def test_prices_do_not_depend_on_the_text_limit() -> None:
    body = "<p>текст </p>" * 2000 + MENU
    page = await service(FixtureFetchClient({URL: f"<html><body>{body}</body></html>"})).open(
        PageRequest(url=URL, prices=True, max_chars=1000)
    )
    assert len(page.prices) == 3


async def test_menu_drawn_by_scripts_is_read() -> None:
    fetch = ScriptedSite(
        "<html><body><p>Меню завантажується, зачекайте будь ласка трошки</p></body></html>",
        f"<html><body>{MENU}</body></html>",
        {},
    )
    page = await service(fetch).open(PageRequest(url=URL, prices=True))
    assert len(page.prices) == 3


async def test_menu_made_of_pictures_is_read() -> None:
    page = await service(ScriptedSite(FLIPBOOK, FLIPBOOK, PICTURES)).open(PageRequest(url=URL, prices=True))
    assert page.ok
    assert page.error is None
    assert [(row.section, row.name, str(row.price), row.currency) for row in page.prices] == [
        ("ПІЦА", "МАРГАРИТА", "165.00", None),
        ("ПІЦА", "САЛЯМІ", "195.00", None),
        ("СУПИ", "БОРЩ", "120.00", None),
    ]
    assert not page.prices_partial


async def test_a_lost_menu_picture_is_reported() -> None:
    pictures = {"https://shop.ua/images/catalog/01.jpg": PICTURES["https://shop.ua/images/catalog/01.jpg"]}
    page = await service(ScriptedSite(FLIPBOOK, FLIPBOOK, pictures)).open(PageRequest(url=URL, prices=True))
    assert len(page.prices) == 2
    assert page.prices_partial


def test_logos_and_other_pictures_are_not_menu_pages() -> None:
    tree = parse_html('<body><img src="/logo-menu.png"><img src="/team.jpg"><img src="/menu-1.jpg"></body>')
    assert tree is not None
    assert [image.url for image in menu_images(tree, "https://shop.ua/about")] == [
        "https://shop.ua/menu-1.jpg"
    ]


def test_recognized_words_far_apart_are_separate_columns() -> None:
    head = "level\tpage\tblock\tpar\tline\tword\tleft\ttop\twidth\theight\tconf\ttext"
    words = [(0, 100, 90, "КАВА"), (110, 100, 88, "ГЛЯСЕ"), (500, 60, 95, "65,00"), (600, 50, 5, "зз")]
    table = [
        f"5\t1\t1\t1\t1\t{i}\t{left}\t10\t{width}\t20\t{conf}\t{text}"
        for i, (left, width, conf, text) in enumerate(words)
    ]
    assert text_with_columns("\n".join([head, *table])) == "КАВА ГЛЯСЕ\t65,00"
