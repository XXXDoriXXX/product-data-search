import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, NamedTuple

from lxml.html import HtmlElement

from pds.extract.price_text import (
    PriceRow,
    PriceValue,
    clean_name,
    currency_of,
    is_name,
    is_size,
    line_row,
    only_currency,
    price_value,
    size_in,
)
from pds.extract.product_cards import _is_marked_old
from pds.extract.structured import _as_list, _dict, _text_of, _types, json_ld_nodes
from pds.extract.values import parse_price

SKIPPED_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "head", "select", "textarea"})
CONTROL_TAGS = frozenset({"button", "label", "option"})
HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "caption", "legend"})
STRONG_TAGS = frozenset({*HEADINGS, "strong", "b", "a", "dt", "th"})
OLD_TAGS = frozenset({"s", "del", "strike"})
NAME_CLASS_RE = re.compile(r"title|name|nazwa|heading|caption", re.I)
PRICE_CLASS_RE = re.compile(r"price|cena|cina|cost|tsina", re.I)
NOT_PRICE_COLUMN_RE = re.compile(
    r"№|вага|вес|waga|weight|к-?сть|кільк|колич|ilość|qty|ккал|kcal|код\b|артик", re.I
)
PRICE_LABEL_RE = re.compile(
    r"^(?:ціна|цена|cena|price|preis)\b|^(?:вартість|стоимость|koszt)\s+(?:тур|послуг|услуг|за|від|от|usługi)"
    r"|^(?:за|per|za|od|від|от|from)\s+(?:\d+\s+|одн\w+\s+)?"
    r"(?:люд|чол|особ|дорос|взросл|ніч|ноч|доб|сут|тур|osob|noc|person|night|adult)",
    re.I,
)
PRICE_COLUMN_RE = re.compile(r"цін|цен|варт|стоим|cena|koszt|price|cost|preis|тариф", re.I)
CALL_TO_ACTION_RE = re.compile(
    r"^(?:замов\w+|купити|купить|в кошик|у кошик|до кошика|в корзину|додати.*|детальн\w*|подробн\w*|обрати|"
    r"вибрати|забронювати|dodaj.*|zamów.*|wybierz.*|do koszyka|add.*|order.*|buy.*|book.*|more|więcej|"
    r"popular\w*|популярн\w*|bestseller\w*|хіт.*|новинка|акція|топ|new|hit|nowość|sale|ціна|цена|вартість|cena|price)$",
    re.I,
)
MAX_PRICE_CHARS = 45
MAX_LINE_CHARS = 220
MAX_CARD_PIECES = 60
MAX_CLIMB = 8
MAX_SAME_NAME = 3
MAX_ROWS = 3000
TIME_LIMIT_S = 4.0


@dataclass
class Piece:
    text: str
    element: HtmlElement
    price: PriceValue | None = None
    old: bool = False


@dataclass
class Page:
    pieces: list[Piece] = field(default_factory=list)
    spans: dict[HtmlElement, tuple[int, int]] = field(default_factory=dict)


Look = tuple[str, str | None]


class PriceList(NamedTuple):
    rows: list[PriceRow]
    complete: bool


def _plain(element: HtmlElement, limit: int) -> str | None:
    parts, length = [], 0
    for part in element.itertext():
        parts.append(part)
        length += len(part.strip())
        if length > limit:
            return None
    return " ".join(" ".join(parts).split())


def _is_old(element: HtmlElement) -> bool:
    return (
        element.tag in OLD_TAGS or "line-through" in (element.get("style") or "") or _is_marked_old(element)
    )


def _whole_price(element: HtmlElement) -> PriceValue | None:
    text = _plain(element, MAX_PRICE_CHARS)
    value = price_value(text) if text else None
    if value is None or value.currency is not None:
        return value
    named_price = PRICE_CLASS_RE.search(f"{element.get('class') or ''} {element.get('itemprop') or ''}")
    return value if named_price else None


def _read(element: HtmlElement, page: Page, old: bool) -> None:
    if not isinstance(element.tag, str) or element.tag in SKIPPED_TAGS:
        return
    start = len(page.pieces)
    old = old or _is_old(element)
    value = _whole_price(element) if element.tag not in CONTROL_TAGS or not len(element) else None
    has_old_part = next(element.iterdescendants(*OLD_TAGS), None) is not None
    if value is not None and not has_old_part:
        page.pieces.append(Piece(_plain(element, MAX_PRICE_CHARS) or "", element, value, old))
    elif not old:
        _add_text(element.text, element, page)
        for child in element:
            _read(child, page, old)
            _add_text(child.tail, element, page)
    page.spans[element] = (start, len(page.pieces))


def _add_text(text: str | None, element: HtmlElement, page: Page) -> None:
    plain = " ".join((text or "").split())
    if not plain:
        return
    value = price_value(plain) if len(plain) <= MAX_PRICE_CHARS else None
    page.pieces.append(Piece(plain, element, value if value and value.currency else None))


def _can_be_name(piece: Piece) -> bool:
    return (
        piece.price is None
        and piece.element.tag not in CONTROL_TAGS
        and is_name(piece.text)
        and not CALL_TO_ACTION_RE.match(clean_name(piece.text))
        and not PRICE_LABEL_RE.match(clean_name(piece.text))
    )


def _best_name(pieces: list[Piece]) -> Piece | None:
    names = [piece for piece in pieces if _can_be_name(piece)]
    headed = (piece for piece in names if _in_heading(piece.element))
    marked = (
        piece
        for piece in names
        if piece.element.tag in STRONG_TAGS or NAME_CLASS_RE.search(piece.element.get("class") or "")
    )
    return next(headed, None) or next(marked, names[0] if names else None)


def _in_heading(element: HtmlElement) -> bool:
    parent = element.getparent()
    return element.tag in HEADINGS or (parent is not None and parent.tag in HEADINGS)


def _card(page: Page, index: int) -> tuple[int, int] | None:
    element = page.pieces[index].element
    for _ in range(MAX_CLIMB):
        element = element.getparent()
        if element is None or element not in page.spans:
            return None
        start, end = page.spans[element]
        if end - start > MAX_CARD_PIECES and not any(
            _can_be_name(piece) for piece in page.pieces[max(start, index - MAX_CARD_PIECES) : index]
        ):
            return None
        if any(_can_be_name(piece) for piece in page.pieces[start:end]):
            return start, end
    return None


def _segment(page: Page, card: tuple[int, int], index: int) -> tuple[list[Piece], list[Piece]]:
    start, end = card
    pieces = page.pieces
    prices = [i for i in range(start, end) if pieces[i].price is not None and not pieces[i].old]
    before = max((i for i in prices if i < index), default=start - 1)
    after = min((i for i in prices if i > index), default=end)
    return pieces[before + 1 : index], pieces[index + 1 : after]


def _size(near: list[Piece], far: list[Piece], name: str, unit: str | None) -> str | None:
    sizes = [piece.text for piece in [*reversed(near), *far] if is_size(piece.text)]
    return clean_name(sizes[0]).strip("()") if sizes else size_in(name) or unit


def _look(element: HtmlElement) -> Look:
    return str(element.tag), element.get("class")


def _section(page: Page, before: int, names: set[str], name_look: Look | None = None) -> str | None:
    for piece in reversed(page.pieces[:before]):
        if piece.element.tag not in HEADINGS or _look(piece.element) == name_look:
            continue
        if is_name(piece.text) and clean_name(piece.text) not in names:
            return clean_name(piece.text)
    return None


class _Found(NamedTuple):
    row: PriceRow
    position: int
    card: tuple[int, int]
    name_look: Look


def _until_next_name(after: list[Piece], card: tuple[int, int], index: int) -> list[Piece]:
    if index + 1 + len(after) >= card[1]:
        return after
    first_name = next((i for i, piece in enumerate(after) if _can_be_name(piece)), len(after))
    return after[:first_name]


def _card_rows(page: Page, deadline: float) -> tuple[list[_Found], bool]:
    found: list[_Found] = []
    last_name: dict[tuple[int, int], Piece] = {}
    name_second: dict[tuple[int, int], bool] = {}
    for index, piece in enumerate(page.pieces):
        if piece.price is None or piece.old:
            continue
        if time.monotonic() > deadline or len(found) >= MAX_ROWS:
            return found, False
        card = _card(page, index)
        if card is None:
            continue
        before, after = _segment(page, card, index)
        if card not in name_second:
            name_second[card] = _best_name(before) is None
        name = _best_name(after if name_second[card] else before) or last_name.get(card)
        if name is None:
            continue
        last_name[card] = name
        title = clean_name(name.text)
        size = _size(before, _until_next_name(after, card, index), title, piece.price.unit)
        found.append(_Found(_row(title, piece.price, size), index, card, _look(name.element)))
    return found, True


def _row(name: str, value: PriceValue, size: str | None, currency: str | None = None) -> PriceRow:
    return PriceRow(
        name=name,
        price=value.low,
        price_max=value.high,
        price_from=value.is_from,
        currency=value.currency or currency,
        size=size,
    )


def _under(row: PriceRow, section: str | None) -> PriceRow:
    return row.model_copy(update={"section": section})


def _without_shared_names(found: list[_Found]) -> list[_Found]:
    uses: dict[tuple[tuple[int, int], str], list[str | None]] = {}
    for item in found:
        uses.setdefault((item.card, item.row.name), []).append(item.row.size)

    def belongs(item: _Found) -> bool:
        sizes = uses[item.card, item.row.name]
        return len(sizes) <= MAX_SAME_NAME or len(set(sizes)) == len(sizes)

    return [item for item in found if belongs(item)]


def _line_rows(page: Page) -> list[_Found]:
    found = []
    for index, piece in enumerate(page.pieces):
        if piece.price is None and len(piece.text) <= MAX_LINE_CHARS:
            row = line_row(piece.text)
            if row is not None:
                found.append(_Found(row, index, (index, index + 1), _look(piece.element)))
    return found


def _cells(row: HtmlElement) -> list[HtmlElement]:
    return [cell for cell in row if cell.tag in ("td", "th")]


def _cell_name(cell: HtmlElement) -> str | None:
    page = Page()
    _read(cell, page, False)
    name = _best_name(page.pieces)
    return clean_name(name.text) if name else None


def _is_header(cells: list[str]) -> bool:
    return not any(price_value(text) for text in cells) and any(cells)


def _price_columns(rows: list[list[str]], header: list[str]) -> list[int]:
    width = max(map(len, rows))
    columns = []
    for column in range(1, width):
        title = header[column] if column < len(header) else ""
        values = [price_value(row[column]) for row in rows if column < len(row) and row[column]]
        priced = [value for value in values if value is not None]
        if not priced or NOT_PRICE_COLUMN_RE.search(title):
            continue
        written = [row[column] for row in rows if column < len(row)]
        sure = (
            any(value.currency for value in priced)
            or PRICE_COLUMN_RE.search(title)
            or currency_of(title)
            or size_in(title)
            or any(re.search(r"\d[.,]\d\d$", text) for text in written)
        )
        if sure:
            columns.append(column)
    return columns


def _table_rows(table: HtmlElement, currency: str | None) -> list[PriceRow]:
    lines = [_cells(row) for row in table.iter("tr")]
    lines = [cells for cells in lines if cells]
    texts = [[_plain(cell, MAX_LINE_CHARS * 3) or "" for cell in cells] for cells in lines]
    priced = [row for row in texts if any(price_value(text) for text in row)]
    if not priced:
        return []
    header: list[str] = next((row for row in texts if len(row) > 1 and _is_header(row)), [])
    columns = _price_columns(priced, header)
    currency = only_currency([*header, *(t for t in table.xpath("./caption//text()"))]) or currency
    rows: list[PriceRow] = []
    section = None
    for cells, row in zip(lines, texts, strict=True):
        if len([text for text in row if text]) == 1 and is_name(row[0]):
            section = clean_name(row[0])
        if len(row) > 1 and _is_header(row) and columns:
            header = row if any(size_in(text) or PRICE_COLUMN_RE.search(text) for text in row) else header
            continue
        name = next((name for cell in cells if (name := _cell_name(cell))), None)
        for column in columns:
            value = price_value(row[column]) if column < len(row) else None
            if name is None or value is None:
                continue
            title = header[column] if column < len(header) else ""
            size = title if is_size(title) else size_in(title) or size_in(name)
            row_read = _row(name, value, size or value.unit, currency)
            rows.append(_under(row_read, section))
    return rows


def _json_ld_items(node: dict[str, Any], section: str | None) -> Iterator[PriceRow]:
    kinds = _types(node)
    name = _text_of(node.get("name"))
    if kinds & {"menu", "menusection", "offercatalog"}:
        inside = None if "menu" in kinds else name
        for key in ("hasMenuSection", "hasMenuItem", "itemListElement"):
            for child in _as_list(node.get(key)):
                yield from _json_ld_items(_dict(child), inside or section)
        return
    for offer in _as_list(node.get("offers")):
        details = _dict(offer)
        price = parse_price(details.get("price") or details.get("lowPrice"))
        title = name or _text_of(_dict(details.get("itemOffered")).get("name"))
        if price is not None and title and is_name(title):
            yield PriceRow(
                name=clean_name(title),
                price=price,
                price_max=parse_price(details.get("highPrice")) if "lowPrice" in details else None,
                currency=_text_of(details.get("priceCurrency")),
                size=_text_of(details.get("name")) if name else size_in(title),
                section=section,
            )


def _json_ld_rows(tree: HtmlElement) -> list[PriceRow]:
    nodes = json_ld_nodes(tree)
    nodes += [_dict(menu) for node in nodes for menu in _as_list(node.get("hasMenu"))]
    menus = [node for node in nodes if _types(node) & {"menu", "offercatalog"}]
    items = [node for node in nodes if _types(node) & {"menuitem", "product", "service", "offer", "event"}]
    return [row for node in menus or items for row in _json_ld_items(node, None)]


def _distinct(rows: list[PriceRow]) -> list[PriceRow]:
    known: dict[tuple[str, str | None, Decimal], PriceRow] = {}
    for row in rows:
        known.setdefault((row.name.lower(), row.size, row.price), row)
    return list(known.values())


def price_rows(tree: HtmlElement) -> PriceList:
    deadline = time.monotonic() + TIME_LIMIT_S
    body = tree.find("body") if tree.tag == "html" else tree
    if body is None:
        body = tree
    page = Page()
    _read(body, page, False)
    currency = only_currency(piece.text for piece in page.pieces)
    found, complete = _card_rows(page, deadline)
    in_tables: list[tuple[int, int, list[PriceRow]]] = []
    for table in body.iter("table"):
        if table in page.spans and table.find(".//table") is None:
            rows = _table_rows(table, currency)
            if rows:
                in_tables.append((*page.spans[table], rows))
    cards = [
        item
        for item in [*_without_shared_names(found), *_line_rows(page)]
        if not any(start <= item.position < end for start, end, _ in in_tables)
    ]
    names = {item.row.name for item in cards}
    placed = [
        (
            item.position,
            item.row.model_copy(update={"section": _section(page, item.position, names, item.name_look)}),
        )
        for item in cards
    ]
    for start, _, rows in in_tables:
        section = _section(page, start, names)
        placed += [(start, _under(row, row.section or section)) for row in rows]
    visible = [row for _, row in sorted(placed, key=lambda item: item[0])]
    visible = [row if row.currency else row.model_copy(update={"currency": currency}) for row in visible]
    seen = {row.name.lower() for row in visible}
    stated = [row for row in _json_ld_rows(tree) if row.name.lower() not in seen]
    rows = _distinct([*visible, *stated])
    return PriceList(rows[:MAX_ROWS], complete and len(rows) <= MAX_ROWS)
