import re
import time
from collections import Counter
from decimal import Decimal
from itertools import islice
from urllib.parse import urldefrag, urljoin

from lxml import etree
from lxml.html import HtmlElement

from pds.domain import OfferData
from pds.extract.structured import ListedProduct
from pds.extract.values import availability_from, image_address, parse_price

CURRENCY_RE = re.compile(r"грн|₴|\buah\b", re.I)
PRICE_RE = re.compile(
    r"^(?:ціна|цена)?\s*:?\s*(\d[\d\s\u00a0\u202f]*(?:[.,]\d{1,2})?)\s*(?:грн|₴|uah)\.?(?:\s*/?\s*шт\.?)?$",
    re.I,
)
NOT_CURRENT_WORDS = frozenset(
    {
        *("old", "oldprice", "priceold", "before", "previous", "crossed", "crossout", "through", "rrp"),
        *("striked", "strike", "strikethrough", "saving", "savings", "economy", "bonus", "bonuses"),
        *("cashback", "credit", "installment", "installments", "parts"),
    }
)
SERVICE_PAGE_RE = re.compile(
    r"/(cart|basket|checkout|compare|comparison|wishlist|favou?rites?|login|account)\b", re.I
)
MAX_PRICE_TEXT = 40
MAX_CARD_TEXT = 5000
MAX_PRICES = 500
MAX_LINKS = 5000
TIME_LIMIT_S = 3.0
MAX_CLIMB = 10
MIN_TITLE_CHARS = 10
MAX_TITLE_CHARS = 300
MIN_CARDS = 2
BUTTON_REPEATS = 3
MAX_LINKS_TO_PRODUCT = 8
MAX_SIDE_PRICE_SHARE = Decimal("0.15")
IMAGE_ATTRIBUTES = ("data-src", "data-lazy", "data-original", "src")


def _text(element: HtmlElement, limit: int) -> str:
    parts: list[str] = []
    length = 0
    for part in element.itertext():
        parts.append(part)
        length += len(part.strip())
        if length > limit:
            break
    return " ".join("".join(parts).split())


def _absolute(url: str, link: str) -> str | None:
    try:
        return urldefrag(urljoin(url, link)).url
    except ValueError:
        return None


def _is_marked_old(element: HtmlElement) -> bool:
    names = f"{element.get('class') or ''} {element.get('id') or ''}".split()
    words = {word.lower() for name in names if ":" not in name for word in re.split(r"[-_]+", name)}
    return bool(words & NOT_CURRENT_WORDS)


def _price_elements(tree: HtmlElement) -> list[tuple[HtmlElement, Decimal]]:
    found: list[tuple[HtmlElement, Decimal]] = []
    seen: set[HtmlElement] = set()
    nodes = (node for node in tree.xpath("//body//text()") if CURRENCY_RE.search(node))
    for node in islice(nodes, MAX_PRICES):
        element = node.getparent()
        if node.is_tail:
            element = element.getparent()
        for _ in range(3):
            if element is None or element.tag in ("script", "style", "body"):
                break
            text = _text(element, MAX_PRICE_TEXT)
            if len(text) > MAX_PRICE_TEXT:
                break
            match = PRICE_RE.match(text)
            price = parse_price(match.group(1)) if match else None
            if price is not None:
                if element not in seen:
                    seen.add(element)
                    found.append((element, price))
                break
            element = element.getparent()
    return found


def _titles(tree: HtmlElement, url: str) -> dict[HtmlElement, tuple[str, str]]:
    links: list[tuple[HtmlElement, str, str]] = []
    page = urldefrag(url).url
    for link in tree.xpath("//a[@href]")[:MAX_LINKS]:
        address = _absolute(url, link.get("href"))
        if (
            address is None
            or address == page
            or not address.startswith(("http://", "https://"))
            or SERVICE_PAGE_RE.search(address)
        ):
            continue
        name = _text(link, MAX_TITLE_CHARS)
        if not MIN_TITLE_CHARS <= len(name) <= MAX_TITLE_CHARS or CURRENCY_RE.search(name):
            name = " ".join((link.get("title") or "".join(link.xpath(".//img/@alt")[:1])).split())
        if MIN_TITLE_CHARS <= len(name) <= MAX_TITLE_CHARS:
            links.append((link, address, name))
    addresses: dict[str, set[str]] = {}
    for _, address, name in links:
        addresses.setdefault(name, set()).add(address)
    uses = Counter(address for _, address, _ in links)
    return {
        link: (address, name)
        for link, address, name in links
        if len(addresses[name]) < BUTTON_REPEATS and uses[address] <= MAX_LINKS_TO_PRODUCT
    }


def _card_of(
    price: HtmlElement, titles: dict[HtmlElement, tuple[str, str]]
) -> tuple[HtmlElement, str, str] | None:
    element = price
    for _ in range(MAX_CLIMB):
        inside = [titles[link] for link in element.iter("a") if link in titles]
        if inside:
            if len({address for address, _ in inside}) > 1:
                return None
            address, _ = inside[0]
            return element, address, max((name for _, name in inside), key=len)
        element = element.getparent()
        if element is None:
            return None
    return None


def _is_old(price: HtmlElement, card: HtmlElement) -> bool:
    element = price
    while element is not None and element is not card:
        if element.tag in ("s", "del", "strike") or "line-through" in (element.get("style") or ""):
            return True
        if _is_marked_old(element):
            return True
        element = element.getparent()
    return any(child.tag in ("s", "del", "strike") for child in price.iter())


def _image(card: HtmlElement, url: str) -> str | None:
    for image in card.iter("img"):
        for attribute in IMAGE_ATTRIBUTES:
            address = image_address(image.get(attribute), url)
            if address is not None:
                return address
    return None


def _only_price(prices: set[Decimal]) -> Decimal | None:
    main = [price for price in prices if price >= max(prices) * MAX_SIDE_PRICE_SHARE]
    return main[0] if len(main) == 1 else None


def card_products(tree: HtmlElement, url: str) -> list[ListedProduct]:
    deadline = time.monotonic() + TIME_LIMIT_S
    etree.strip_tags(tree, etree.Comment)
    titles = _titles(tree, url)
    cards: dict[str, tuple[HtmlElement, str]] = {}
    prices: dict[str, set[Decimal]] = {}
    for element, price in _price_elements(tree):
        if time.monotonic() > deadline:
            return []
        found = _card_of(element, titles)
        if found is None:
            continue
        card, address, name = found
        cards.setdefault(address, (card, name))
        if not _is_old(element, card):
            prices.setdefault(address, set()).add(price)
    if len(cards) < MIN_CARDS:
        return []
    products = []
    for address, (card, name) in cards.items():
        offer = OfferData(
            price=_only_price(prices.get(address, set())),
            url=address,
            availability=availability_from(_text(card, MAX_CARD_TEXT)),
        )
        products.append(ListedProduct(name, address, offer, image_url=_image(card, url)))
    return products
