import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urljoin

from pds.domain import Availability

_SCHEMA_AVAILABILITY = {
    "instock": Availability.IN_STOCK,
    "instoreonly": Availability.IN_STOCK,
    "onlineonly": Availability.IN_STOCK,
    "limitedavailability": Availability.IN_STOCK,
    "outofstock": Availability.OUT_OF_STOCK,
    "soldout": Availability.OUT_OF_STOCK,
    "discontinued": Availability.OUT_OF_STOCK,
    "preorder": Availability.PREORDER,
    "presale": Availability.PREORDER,
    "backorder": Availability.ON_ORDER,
    "madetoorder": Availability.ON_ORDER,
}
_TEXT_AVAILABILITY: list[tuple[re.Pattern[str], Availability]] = [
    (
        re.compile(
            r"немає в наявн|нема в наявн|нет в наличи|закінчи|закончил|відсутн|out of stock|"
            r"не продається|снят",
            re.I,
        ),
        Availability.OUT_OF_STOCK,
    ),
    (re.compile(r"передзамовл|предзаказ|pre-?order", re.I), Availability.PREORDER),
    (re.compile(r"під замовлення|под заказ|очікується|ожидается|on order", re.I), Availability.ON_ORDER),
    (
        re.compile(
            r"в наявності|є в наявн|в наличии|есть в наличии|готовий до відправ|in stock|"
            r"закінчується|заканчивается",
            re.I,
        ),
        Availability.IN_STOCK,
    ),
]
_PRICE_RE = re.compile(r"(\d{1,3}(?:[\s  ]\d{3})+|\d+)(?:[.,](\d{1,2}))?")


def image_address(value: object, base: str = "") -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        return image_address(value.get("contentUrl") or value.get("url"), base)
    text = str(value or "").strip()
    if not text or text.startswith("data:") or "placeholder" in text:
        return None
    address = urljoin(base, text)
    return address if address.startswith(("https://", "http://")) else None


def availability_from(value: object) -> Availability:
    if value is None:
        return Availability.UNKNOWN
    if isinstance(value, bool):
        return Availability.IN_STOCK if value else Availability.OUT_OF_STOCK
    text = str(value).strip()
    key = text.rsplit("/", 1)[-1].lower().replace("_", "").replace(" ", "")
    if key in _SCHEMA_AVAILABILITY:
        return _SCHEMA_AVAILABILITY[key]
    if text.lower() in ("true", "1", "available", "yes"):
        return Availability.IN_STOCK
    if text.lower() in ("false", "0", "unavailable", "no"):
        return Availability.OUT_OF_STOCK
    for pattern, availability in _TEXT_AVAILABILITY:
        if pattern.search(text):
            return availability
    return Availability.UNKNOWN


def parse_price(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float | Decimal):
        price = Decimal(str(value))
        return price if price > 0 else None
    m = _PRICE_RE.search(str(value))
    if not m:
        return None
    integer = re.sub(r"[\s  ]", "", m.group(1))
    try:
        price = Decimal(f"{integer}.{m.group(2)}" if m.group(2) else integer)
    except InvalidOperation:
        return None
    return price if price > 0 else None


def currency_from(value: object) -> str:
    text = str(value or "").strip().upper()
    if text in ("", "UAH", "ГРН", "ГРН.", "₴"):
        return "UAH"
    if text in ("USD", "$"):
        return "USD"
    if text in ("EUR", "€"):
        return "EUR"
    return text[:3] or "UAH"


def parse_date(value: object) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    for candidate in (text, text.replace("Z", "+00:00"), text[:10]):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    m = re.match(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    if m:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=UTC)
    return None
