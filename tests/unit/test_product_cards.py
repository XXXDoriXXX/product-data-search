import time
from decimal import Decimal

import pytest

from pds.extract.product_cards import card_products
from pds.extract.structured import parse_html

PAGE = "https://shop.ua/search?q=x"


def card(name: str, prices: str, slug: str) -> str:
    return (
        f'<div class="card"><a href="/{slug}"><img data-src="/img/{slug}.jpg"></a>'
        f'<a href="/{slug}">{name}</a>{prices}<span>В наявності</span>'
        f'<a href="/cart/add/{slug}">Додати у кошик</a></div>'
    )


def read(first_prices: str) -> dict[str, Decimal | None]:
    html = (
        "<html><body><div>"
        + card("Чайник Bosch TWK3A011", first_prices, "a")
        + card("Чайник Tefal KO1501", "<b>800 грн</b>", "b")
        + card("Чайник Philips HD9350", "<b>1 100 ₴</b>", "c")
        + "</div></body></html>"
    )
    tree = parse_html(html)
    assert tree is not None
    return {item.name: item.offer.price for item in card_products(tree, PAGE) if item.offer}


@pytest.mark.parametrize(
    ("prices", "expected"),
    [
        ("<b>1 299 грн</b>", Decimal("1299")),
        ("<span>1&nbsp;299,50</span> <span>грн</span>", None),
        ("<p><span>1&nbsp;299,50</span> <span>грн</span></p>", Decimal("1299.50")),
        ('<s>1 500 грн</s><b class="new">1 299 грн</b>', Decimal("1299")),
        ('<span class="price-old">1 500 грн</span><span class="price-new">1 299 грн</span>', Decimal("1299")),
        ('<span class="text-gray line-through">1 500 грн</span><b>1 299 грн</b>', Decimal("1299")),
        ("<b>1 299 грн</b><i>25 грн</i>", Decimal("1299")),
        ("<b>1 500 грн</b><b>1 299 грн</b>", None),
        ("<b>від 200 грн на місяць</b>", None),
    ],
)
def test_the_current_price_is_read_and_a_doubtful_one_is_left_empty(
    prices: str, expected: Decimal | None
) -> None:
    assert read(prices).get("Чайник Bosch TWK3A011") == expected


def test_a_card_carries_its_own_link_photo_and_stock() -> None:
    tree = parse_html(
        "<html><body>"
        + card("Чайник Bosch TWK3A011", "<b>1 299 грн</b>", "a")
        + card("Чайник Tefal KO1501", "<b>800 грн</b>", "b")
        + "</body></html>"
    )
    assert tree is not None
    first = card_products(tree, PAGE)[0]
    assert first.url == "https://shop.ua/a"
    assert first.image_url == "https://shop.ua/img/a.jpg"
    assert first.offer is not None
    assert first.offer.availability == "in_stock"


def test_a_page_with_one_price_is_not_a_list_of_products() -> None:
    tree = parse_html("<html><body>" + card("Чайник Bosch TWK3A011", "<b>5 грн</b>", "a") + "</body></html>")
    assert tree is not None
    assert card_products(tree, PAGE) == []


def test_a_broken_link_and_split_text_do_not_lose_the_products() -> None:
    assert read('<a href="http://[bad">Зламане посилання тут</a><b>1 299<!-- --> грн</b>') == {
        "Чайник Bosch TWK3A011": Decimal("1299"),
        "Чайник Tefal KO1501": Decimal("800"),
        "Чайник Philips HD9350": Decimal("1100"),
    }


def test_a_hostile_page_cannot_hold_the_reader() -> None:
    depth = "<div>" * 200 + "<b>1 грн</b>" * 20000 + "</div>" * 200
    links = "".join(f'<a href="/p{n}">Товар номер {n} з назвою</a>' for n in range(20000))
    tree = parse_html(f"<html><body>{depth}{links}</body></html>")
    assert tree is not None
    started = time.monotonic()
    card_products(tree, PAGE)
    assert time.monotonic() - started < 6
