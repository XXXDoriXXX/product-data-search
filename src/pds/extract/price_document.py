import re

from pds.extract.price_text import (
    ANY_CURRENCY,
    FROM,
    NUMBER,
    SIZE_RE,
    PriceRow,
    clean_name,
    currency_of,
    is_name,
    line_row,
    only_currency,
    price_value,
    size_in,
)

SURE_PRICE_RE = re.compile(
    rf"(?<![\w.,/])(?:(?:{FROM})\s+)?"
    rf"(?:\d{{1,3}}(?:[ \u00a0]\d{{3}}){{0,3}}|\d+)[.,]\d\d(?![\d.])\s*(?:{ANY_CURRENCY})?"
    rf"|(?<![\w.,/])(?:(?:{FROM})\s+)?(?:{NUMBER})\s*(?:{ANY_CURRENCY})",
    re.I,
)
BADGE_RE = re.compile(r"^\W*\w{1,3}[»>]\s*")
STRAY_NUMBER_RE = re.compile(r"^[\s|]*\d+\b")
COLUMN_GAP = "\t"
EDGE = " |\t"
MIN_PLAIN_ROWS = 3
MAX_SECTION_CHARS = 40
MAX_TEXT_CHARS = 500_000
MAX_LINE_CHARS = 2000


def _nearest(written: str) -> str:
    return next((part for part in reversed(written.split(COLUMN_GAP)) if part.strip(" |")), "")


def _priced(line: str, last_name: str | None) -> list[PriceRow]:
    rows: list[PriceRow] = []
    start = 0
    for match in SURE_PRICE_RE.finditer(line):
        value = price_value(match.group(0).strip())
        written = line[start : match.start()]
        tail = line[match.end() :]
        size = SIZE_RE.match(tail.lstrip(EDGE))
        stray = STRAY_NUMBER_RE.match(tail)
        skipped = len(tail) - len(tail.lstrip(EDGE)) + size.end() if size else stray.end() if stray else 0
        start = match.end() + skipped
        name = clean_name(BADGE_RE.sub("", _nearest(written)))
        if name.startswith("(") and last_name:
            name = f"{last_name} {name}"
        if value is None or not is_name(name):
            continue
        last_name = name
        rows.append(
            PriceRow(
                name=name,
                price=value.low,
                price_from=value.is_from,
                currency=value.currency,
                size=size.group(0).strip() if size else size_in(name),
            )
        )
    return rows


def _heading(lines: list[str], index: int) -> str | None:
    line = lines[index].strip()
    after_gap = index == 0 or not lines[index - 1].strip()
    if after_gap and line.isupper() and len(line) <= MAX_SECTION_CHARS and is_name(line):
        return clean_name(line)
    return None


def document_prices(text: str, read_from: str, section: str | None = None) -> list[PriceRow]:
    lines = [line for line in text[:MAX_TEXT_CHARS].splitlines() if len(line) <= MAX_LINE_CHARS]
    exact = any(SURE_PRICE_RE.search(line) for line in lines)
    rows: list[PriceRow] = []
    heading = section
    for index, line in enumerate(lines):
        if exact:
            found = _priced(line, rows[-1].name if rows else None)
        else:
            plain = line_row(line, currency_needed=False)
            found = [plain] if plain else []
        if not found and section is None:
            heading = _heading(lines, index) or heading
        rows += [row.model_copy(update={"section": heading, "read_from": read_from}) for row in found]
    if not exact and len(rows) < MIN_PLAIN_ROWS:
        return []
    currency = only_currency(line for line in lines if currency_of(line))
    return [row if row.currency else row.model_copy(update={"currency": currency}) for row in rows]
