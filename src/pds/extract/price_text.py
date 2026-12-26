import re
from collections.abc import Iterable
from decimal import Decimal
from typing import NamedTuple

from pydantic import BaseModel, Field

from pds.extract.values import parse_price

CURRENCIES = {
    "UAH": r"грн\b\.?|гривень|гривні|₴|uah\b",
    "PLN": r"zł(?!\w)|\bzl\b|(?<=\d)zl\b|pln\b",
    "EUR": r"€|eur\b|євро\b|евро\b",
    "USD": r"\$|usd\b",
    "GBP": r"£|gbp\b",
    "CZK": r"kč(?!\w)|czk\b",
    "RON": r"\blei\b|(?<=\d)lei\b|ron\b",
    "HUF": r"\bft\b|(?<=\d)ft\b|huf\b",
    "CHF": r"chf\b",
    "TRY": r"₺|\btl\b|(?<=\d)tl\b",
    "GEL": r"₾|gel\b",
    "MDL": r"mdl\b",
    "BGN": r"лв\b\.?|bgn\b",
    "RUB": r"₽|руб\b\.?|rub\b",
}
ANY_CURRENCY = "|".join(CURRENCIES.values())
CURRENCY_RE = re.compile("|".join(f"(?P<{code}>{pattern})" for code, pattern in CURRENCIES.items()), re.I)
NUMBER = r"\d{1,3}(?:[ \u00a0\u202f'’]\d{3}){1,3}(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?(?:,-|\.-)?"
FROM = r"від|вiд|от|from|od|ab|desde|starting at"
LABEL = r"(?:ціна|цена|вартість|стоимость|cena|price|preis)\s*:?\s*"
UNIT = r"(?:\s*(?:/|за|per|pro)\s*\.?\s*(?P<unit>\d*\s?[^\W\d_]{1,12}\.?))?"
PRICE_RE = re.compile(
    rf"^(?:{LABEL})?(?P<from>(?:{FROM})\s+)?(?P<before>{ANY_CURRENCY})?\s*(?P<low>{NUMBER})"
    rf"(?:\s*(?:{ANY_CURRENCY})?\s*(?:[-–—]|до|do|to)\s*(?P<high>{NUMBER}))?"
    rf"\s*(?P<after>{ANY_CURRENCY})?(?P<open>\s*\+)?{UNIT}$",
    re.I,
)
MEASURES = (
    r"кг|гр?|мл|л|см|мм|м²|м2|м|шт|хв|год|порц\w*|ос\w*|дн\w*|ноч\w*|мин|час\w*|"
    r"kg|gr?|ml|l|cm|mm|m|pcs|szt|min|h|os|oz"
)
SIZE_RE = re.compile(
    rf"(?<![\w.,])(?:[øØ⌀]\s*\d+(?:\s*(?:cm|см))?"
    rf"|\d+(?:[.,]\d+)?(?:\s*[/xх×+-]\s*\d+(?:[.,]\d+)?)*\s?(?:{MEASURES})(?!\w)\.?"
    rf"|R\s?\d{{2}}(?:\s*[-–/]\s*R?\s?\d{{2}})?(?!\w))",
    re.I,
)
SIZE_WORDS_RE = re.compile(
    r"^(?:xxs|xs|s|m|l|xl|xxl|маленьк\w+|мал\w+|середн\w+|велик\w+|стандарт\w*|mał\w+|średni\w+|duż\w+|"
    r"small|medium|large|standard|коротк\w+|довг\w+|krótk\w+|dług\w+)$",
    re.I,
)
LINE_START = r"^(?P<name>.+?)(?:\s*[.…_·]{2,}\s*|\s*[:–—|-]\s*|\s+)"
LINE_PRICE = rf"(?:(?:{FROM})\s+)?(?:(?:{ANY_CURRENCY})\s*)?(?:{NUMBER})"
LINE_END = rf"\s*(?:{ANY_CURRENCY})?)$"
LINE_WITH_RANGE_RE = re.compile(rf"{LINE_START}(?P<price>{LINE_PRICE}\s*[-–—]\s*(?:{NUMBER}){LINE_END}", re.I)
LINE_RE = re.compile(rf"{LINE_START}(?P<price>{LINE_PRICE}{LINE_END}", re.I)
WIDEST_RANGE = 5
NOT_FOR_SALE_RE = re.compile(
    r"знижк|скидк|rabat|zniżk|бонус|кешб|кэшб|cashback|discount|\boff\b|подарун|економ|заощад", re.I
)
MAX_PRICE = Decimal(10_000_000)
MAX_NAME_CHARS = 160
MAX_LINE_CHARS = 220


class PriceRow(BaseModel):
    name: str
    price: Decimal = Field(description="The lowest price when the page gives a range")
    price_max: Decimal | None = Field(default=None, description="The highest price of a range")
    price_from: bool = Field(default=False, description="True for 'from 200': the final price may be higher")
    currency: str | None = Field(default=None, description="ISO code, null when the page does not say")
    size: str | None = Field(default=None, description="Size, weight, volume, duration or unit")
    section: str | None = Field(default=None, description="Heading the row stands under")
    read_from: str = Field(default="page", description="'page', 'document' or 'image' (recognized text)")


class PriceValue(NamedTuple):
    low: Decimal
    high: Decimal | None
    is_from: bool
    currency: str | None
    unit: str | None


def currency_of(text: str) -> str | None:
    found = CURRENCY_RE.search(text)
    return found.lastgroup if found else None


def only_currency(texts: Iterable[str]) -> str | None:
    found = {match.lastgroup for text in texts for match in CURRENCY_RE.finditer(text)}
    return found.pop() if len(found) == 1 else None


def price_value(text: str) -> PriceValue | None:
    match = PRICE_RE.match(" ".join(text.split()))
    low = _amount(match["low"]) if match else None
    if match is None or low is None:
        return None
    high = _amount(match["high"]) if match["high"] else None
    if high is not None and not low < high <= low * WIDEST_RANGE:
        return None
    return PriceValue(low, high, bool(match["from"] or match["open"]), currency_of(text), match["unit"])


def _amount(text: str) -> Decimal | None:
    price = parse_price(re.sub(r"['’]|[.,]-$", "", text))
    return price if price is not None and price <= MAX_PRICE else None


def size_in(text: str) -> str | None:
    found = SIZE_RE.search(text)
    return found.group(0).strip() if found else None


def is_size(text: str) -> bool:
    plain = text.strip(" ()[],;:/|-–")
    rest = SIZE_RE.sub("", plain).strip(" ()[],;:/|-–")
    return bool(plain) and (bool(SIZE_WORDS_RE.match(plain)) or (rest != plain and not rest))


def clean_name(text: str) -> str:
    return " ".join(text.split()).strip(" .…·•*:;,|-–—_")


def is_name(text: str) -> bool:
    name = clean_name(text)
    return (
        len(name) <= MAX_NAME_CHARS
        and sum(c.isalpha() for c in name) >= 2
        and not NOT_FOR_SALE_RE.search(name)
        and not is_size(name)
        and price_value(name) is None
    )


def _name_and_price(line: str) -> tuple[str, PriceValue] | None:
    for pattern in (LINE_WITH_RANGE_RE, LINE_RE):
        match = pattern.match(line)
        value = price_value(match["price"]) if match else None
        if match is not None and value is not None:
            return match["name"], value
    return None


def line_row(line: str, currency_needed: bool = True) -> PriceRow | None:
    if len(line) > MAX_LINE_CHARS:
        return None
    found = _name_and_price(" ".join(line.split()))
    if found is None or not is_name(found[0]):
        return None
    name, value = clean_name(found[0]), found[1]
    if value.currency is None and currency_needed:
        return None
    return PriceRow(
        name=name,
        price=value.low,
        price_max=value.high,
        price_from=value.is_from,
        currency=value.currency,
        size=size_in(name),
    )
