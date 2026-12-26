import time
from decimal import Decimal

import pytest

from pds.extract import price_rows as reader
from pds.extract.price_document import document_prices
from pds.extract.price_rows import price_rows
from pds.extract.price_text import PriceRow
from pds.extract.structured import parse_html


def rows_of(body: str) -> list[PriceRow]:
    tree = parse_html(f"<html><body>{body}</body></html>")
    assert tree is not None
    return price_rows(tree).rows


def brief(rows: list[PriceRow]) -> list[tuple[str, str, str | None, str | None]]:
    return [(row.name, str(row.price), row.currency, row.size) for row in rows]


def test_menu_cards_keep_name_price_size_and_section() -> None:
    rows = rows_of(
        """<h2>Піца</h2>
        <div class="card"><h3>Маргарита</h3><p>томати, сир</p><span>189 грн</span><span>450 г</span></div>
        <div class="card"><h3>Папероні</h3><p>салямі</p><span>229 грн</span><span>500 г</span></div>
        <h2>Напої</h2>
        <div class="card"><h3>Узвар</h3><span>45 грн</span><span>0,5 л</span></div>"""
    )
    assert brief(rows) == [
        ("Маргарита", "189", "UAH", "450 г"),
        ("Папероні", "229", "UAH", "500 г"),
        ("Узвар", "45", "UAH", "0,5 л"),
    ]
    assert [row.section for row in rows] == ["Піца", "Піца", "Напої"]


def test_table_columns_with_sizes_become_separate_rows() -> None:
    rows = rows_of(
        """<h2>Pizza</h2><p>Dostawa 10 zł</p>
        <table><tr><td></td><td>30 cm</td><td>40 cm</td></tr>
        <tr><td><strong>1. CURRY</strong> ser, kurczak</td><td>44,00</td><td>58,00</td></tr></table>"""
    )
    assert ("1. CURRY", "44.00", "PLN", "30 cm") in brief(rows)
    assert ("1. CURRY", "58.00", "PLN", "40 cm") in brief(rows)


def test_service_price_list_takes_currency_from_the_header_and_skips_other_numbers() -> None:
    rows = rows_of(
        """<table><tr><th>№</th><th>Послуга</th><th>Час, хв</th><th>Ціна, грн</th></tr>
        <tr><td>1</td><td>Балансування</td><td>20</td><td>300</td></tr>
        <tr><td>2</td><td>Ремонт проколу</td><td>30</td><td>від 250</td></tr></table>"""
    )
    assert brief(rows) == [("Балансування", "300", "UAH", None), ("Ремонт проколу", "250", "UAH", None)]
    assert [row.price_from for row in rows] == [False, True]


def test_trip_cards_use_the_trip_name_not_the_price_label() -> None:
    card = '<div class="tour"><a href="/{0}">{1}</a><div>за 1 людину</div><b>від 9 690 грн</b></div>'
    rows = rows_of(card.format(1, "Вікенд у Будапешті") + card.format(2, "Стамбул з Києва"))
    assert brief(rows) == [
        ("Вікенд у Будапешті", "9690", "UAH", None),
        ("Стамбул з Києва", "9690", "UAH", None),
    ]


def test_prices_without_their_own_names_are_left_out() -> None:
    assert rows_of("<h2>Гарячі пропозиції</h2>" + "<div><b>від 9 690 грн</b></div>" * 8) == []


def test_unknown_currency_stays_unknown() -> None:
    [row] = rows_of('<div><h3>Лате</h3><span class="price">65</span></div>')
    assert row.price == Decimal(65)
    assert row.currency is None


def test_crossed_out_price_and_discounts_are_not_prices() -> None:
    rows = rows_of(
        "<div><h3>Комбо</h3><del>300 грн</del><span>250 грн</span></div>"
        "<p>Перше замовлення – знижка 100 грн</p>"
    )
    assert brief(rows) == [("Комбо", "250", "UAH", None)]


def test_a_long_price_list_is_read_to_the_end() -> None:
    items = "".join(f"<li>Послуга {i} повна – {i + 100} грн</li>" for i in range(1500))
    rows = rows_of("<ul>" + items + "</ul>")
    assert len(rows) == 1500
    assert rows[-1].price == Decimal(1599)


def test_a_number_in_the_name_is_not_a_price_range() -> None:
    [row] = rows_of("<ul><li>Категорія 1 – 300 грн</li></ul>")
    assert (row.name, row.price, row.price_max) == ("Категорія 1", Decimal(300), None)
    [row] = rows_of("<ul><li>Стрижка: 300–450 грн</li></ul>")
    assert (row.name, row.price, row.price_max) == ("Стрижка", Decimal(300), Decimal(450))


def test_schema_org_menu_is_read() -> None:
    [row] = rows_of(
        """<script type="application/ld+json">{"@type": "Restaurant", "hasMenu": {"@type": "Menu",
        "hasMenuSection": {"@type": "MenuSection", "name": "Zupy", "hasMenuItem":
        {"@type": "MenuItem", "name": "Barszcz", "offers":
        {"price": "18", "priceCurrency": "PLN"}}}}}</script>"""
    )
    assert (row.name, row.price, row.currency, row.section) == ("Barszcz", Decimal(18), "PLN", "Zupy")


def test_recognized_menu_text_keeps_columns_apart() -> None:
    text = "ТІРАМІСУ\t155,00\t170г\tЕСПРЕСО\t50,00\t30мл\nФОНДАН\tЛАТЕ\t65,00\t2202\n310,00\t2602"
    rows = document_prices(text, "image", "ДЕСЕРТИ")
    assert brief(rows) == [
        ("ТІРАМІСУ", "155.00", None, "170г"),
        ("ЕСПРЕСО", "50.00", None, "30мл"),
        ("ЛАТЕ", "65.00", None, None),
    ]
    assert {(row.section, row.read_from) for row in rows} == {("ДЕСЕРТИ", "image")}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Стрижка ..... 300\nФарбування ..... 900\nУкладка ..... 250", 3),
        ("Працюємо з 2015\nТелефон 0501234567", 0),
    ],
)
def test_plain_text_price_list_needs_several_lines(text: str, expected: int) -> None:
    assert len(document_prices(text, "document")) == expected


def test_a_heading_with_the_look_of_a_name_is_not_a_section() -> None:
    rows = rows_of(
        """<h2 class="s">Кава</h2><div><h3>Лате</h3><p>молоко</p><b>65 грн</b></div>
        <div><h3>Сезонний напій</h3><p>запитайте</p></div><div><h3>Раф</h3><p>ваніль</p><b>75 грн</b></div>"""
    )
    assert {row.name: row.section for row in rows} == {"Лате": "Кава", "Раф": "Кава"}


@pytest.mark.parametrize(
    "body",
    [
        "<p>" + "1 " * 100_000 + "</p>",
        ("<p>" + "а - " * 54 + "</p>") * 8_000,
        "<h3>Лате</h3>" * 20_000 + "<p>Кава – 65 грн</p>" * 10_000,
        "<table>" + ("<tr>" + "<td>1</td>" * 2_000 + "</tr>") * 60 + "</table>",
        "<div>" + "<i>5 грн</i>" * 30_000 + "</div>",
    ],
    ids=["long text", "dashes", "many headings", "wide table", "many prices"],
)
def test_a_hostile_page_cannot_hold_the_reader(body: str) -> None:
    started = time.monotonic()
    rows_of(body)
    assert time.monotonic() - started < 8


def test_a_hostile_document_cannot_hold_the_reader() -> None:
    started = time.monotonic()
    document_prices("111 " * 2_000_000, "document")
    document_prices(("111 " * 499 + "\n") * 5_000, "document")
    assert time.monotonic() - started < 8


def test_a_table_cut_by_the_time_limit_is_reported_as_incomplete(monkeypatch: pytest.MonkeyPatch) -> None:
    row = "<tr><td>Послуга</td><td>" + "<i>1</i>" * 30 + "</td><td>300 грн</td></tr>"
    tree = parse_html(f"<html><body><table>{row * 20_000}</table></body></html>")
    assert tree is not None
    monkeypatch.setattr(reader, "TIME_LIMIT_S", 0.3)
    started = time.monotonic()
    found = price_rows(tree)
    assert time.monotonic() - started < 2
    assert not found.complete


def test_one_table_cannot_give_endless_rows() -> None:
    tree = parse_html("<table>" + "<tr><td>Послуга</td><td>300 грн</td></tr>" * 4_000 + "</table>")
    assert tree is not None
    assert not price_rows(tree).complete
