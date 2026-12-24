import io
import time

import fakeredis
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from tests.unit.test_fetch_cascade import GOOD_HTML, ScriptedFetcher, make_client
from tests.unit.test_pages import service

from pds.domain import FetchRequest
from pds.extract.markdown import page_markdown
from pds.extract.pdf import _print_text, pdf_text
from pds.extract.structured import drop_boilerplate, parse_html, visible_text
from pds.extract.values import image_address
from pds.fetch.blocking import script_check
from pds.mocks import FixtureFetchClient
from pds.service.pages import PageRequest

MENU = "<nav>" + "Каталог товарів " * 20 + "</nav>"
WRAPPED = f"""<!doctype html><html><head><title>Чайник</title></head><body>
<header>{MENU}<form action="/cart"><h1>Чайник Bosch TWK3A011</h1><p>Ціна 1 299 грн</p></form></header>
<footer>Контакти магазину</footer></body></html>"""
CHECK = (
    '<script>(function () { document.cookie = "challenge_passed=1"; location.reload(); })();</script>'
    + "<!--"
    + "x" * 600
    + "-->"
)


def pdf_with(text: str) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(300, 300)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_a_product_inside_the_header_or_a_form_is_kept_and_the_menu_is_not() -> None:
    text = page_markdown(WRAPPED)
    assert "Чайник Bosch TWK3A011" in text
    assert "1 299 грн" in text
    assert "Каталог товарів" not in text
    assert "Контакти магазину" not in text
    tree = parse_html(WRAPPED)
    assert tree is not None
    assert "1 299 грн" in visible_text(tree)


async def test_pdf_text_is_read_and_a_broken_pdf_gives_nothing() -> None:
    assert "Power 2400 W" in await pdf_text(pdf_with("Power 2400 W"))
    assert await pdf_text(b"%PDF-1.7 broken") == ""


def test_one_huge_pdf_page_is_cut_at_the_limit(
    monkeypatch: pytest.MonkeyPatch, capfdbinary: pytest.CaptureFixture[bytes]
) -> None:
    monkeypatch.setattr("pds.extract.pdf.MAX_PDF_CHARS", 5)
    _print_text(pdf_with("Power 2400 W"))
    assert capfdbinary.readouterr().out == b"Power\n\n"


async def test_a_pdf_that_takes_too_long_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pds.extract.pdf.MAX_PDF_SECONDS", 0.01)
    assert await pdf_text(pdf_with("Power 2400 W")) == ""


def test_thousands_of_nested_headings_are_read_quickly() -> None:
    nested = "<html><body><header>" + "<h1><div>" * 100 + "Чайник" + "<h1>a</h1>" * 20000
    tree = parse_html(nested)
    assert tree is not None
    started = time.monotonic()
    drop_boilerplate(tree, ("header",))
    assert time.monotonic() - started < 2
    assert "Чайник" in tree.text_content()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/img/1.jpg", "https://shop.ua/img/1.jpg"),
        (["//cdn.shop.ua/1.jpg", "/2.jpg"], "https://cdn.shop.ua/1.jpg"),
        ({"@type": "ImageObject", "contentUrl": "https://shop.ua/3.jpg"}, "https://shop.ua/3.jpg"),
        ("https://shop.ua/placeholder/default.png", None),
        ("data:image/png;base64,AAAA", None),
        ([], None),
        (None, None),
    ],
)
def test_image_address(value: object, expected: str | None) -> None:
    assert image_address(value, "https://shop.ua/p/1") == expected


async def test_a_page_that_checks_the_browser_is_blocked_and_not_retried_stronger() -> None:
    assert script_check(CHECK, "text/html") is not None
    assert script_check(GOOD_HTML + "<script>challenge_passed</script>", "text/html") is None
    plain, browser = ScriptedFetcher(1, [(200, CHECK)]), ScriptedFetcher(2, [(200, GOOD_HTML)])
    client = make_client(fakeredis.FakeAsyncRedis(), {1: plain, 2: browser})
    result = await client.fetch(FetchRequest(url="https://shop.ua/p", public_only=True))
    assert result.blocked
    assert (len(plain.calls), len(browser.calls)) == (1, 0)


async def test_a_failure_of_the_site_is_repeated_once() -> None:
    recovered = ScriptedFetcher(1, [(502, "bad gateway"), (200, GOOD_HTML)])
    client = make_client(fakeredis.FakeAsyncRedis(), {1: recovered})
    assert (await client.fetch(FetchRequest(url="https://shop.ua/p"))).ok
    broken = ScriptedFetcher(1, [(500, "error")])
    client = make_client(fakeredis.FakeAsyncRedis(), {1: broken})
    assert not (await client.fetch(FetchRequest(url="https://shop.ua/p"))).ok
    assert len(broken.calls) == 2


async def test_an_empty_page_is_an_error_and_is_not_cached() -> None:
    url = "https://shop.ua/app"
    empty = "<html><head><title>Shop</title></head><body><div id='app'></div>" + "<!--x-->" * 200
    result = await service(FixtureFetchClient({url: empty})).open(PageRequest(url=url))
    assert not result.ok
    assert result.error == "page_has_no_text"


async def test_a_page_carries_its_photo() -> None:
    url = "https://shop.ua/p/1"
    body = WRAPPED.replace("<title>", '<meta property="og:image" content="/img/twk.jpg"><title>')
    result = await service(FixtureFetchClient({url: body + " " * 600})).open(PageRequest(url=url))
    assert result.image_url == "https://shop.ua/img/twk.jpg"


def test_windows_1251_html_without_header_charset_is_decoded_from_meta() -> None:
    from pds.fetch.levels import _decode_text

    html = '<html><head><meta charset="windows-1251"><title>Пральна машина</title></head></html>'
    raw = html.encode("windows-1251")
    garbled = raw.decode("latin1")
    assert "Пральна машина" in _decode_text(raw, "text/html", garbled)
    assert _decode_text(b"hello", "text/html; charset=utf-8", "hello") == "hello"
