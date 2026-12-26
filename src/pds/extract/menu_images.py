import re
from typing import NamedTuple
from urllib.parse import urljoin

from lxml.html import HtmlElement

from pds.extract.price_text import clean_name, is_name

MENU_RE = re.compile(
    r"menu|меню|catalog|каталог|прайс|price|cennik|cena|ціни|цены|karta|картк|barna|flip", re.I
)
IMAGE_IN_SCRIPT_RE = re.compile(r"""["']([^"'\s<>]+\.(?:jpe?g|png|webp)(?:\?[^"'\s<>]*)?)["']""", re.I)
TITLE_AFTER_RE = re.compile(
    r"""^\s*,\s*["']?(?:title|caption|name|alt)["']?\s*:\s*["']([^"']{2,80})["']""", re.I
)
SMALL_PICTURE_RE = re.compile(r"logo|icon|favicon|sprite|thumb|avatar|banner", re.I)
IMAGE_LINK_RE = re.compile(r"\.(?:jpe?g|png|webp)(?:\?|$)", re.I)
MAX_IMAGES = 12


class MenuImage(NamedTuple):
    url: str
    title: str | None


def _candidates(tree: HtmlElement) -> list[tuple[str, str]]:
    found = [
        (address, image.get("alt") or image.get("title") or "")
        for image in tree.iter("img")
        if (address := image.get("data-src") or image.get("src"))
    ]
    found += [
        (link.get("href"), link.get("title") or "")
        for link in tree.iter("a")
        if IMAGE_LINK_RE.search(link.get("href") or "")
    ]
    for script in tree.iter("script"):
        code = script.text or ""
        for match in IMAGE_IN_SCRIPT_RE.finditer(code):
            title = TITLE_AFTER_RE.match(code[match.end() :][:120])
            found.append((match.group(1).replace("\\/", "/"), title.group(1) if title else ""))
    return found


def menu_images(tree: HtmlElement, page_url: str) -> list[MenuImage]:
    page_is_menu = MENU_RE.search(f"{page_url} {tree.findtext('.//title') or ''}") is not None
    images: dict[str, MenuImage] = {}
    for address, title in _candidates(tree):
        if address.startswith("data:") or SMALL_PICTURE_RE.search(address):
            continue
        if not MENU_RE.search(f"{address} {title}") and not page_is_menu:
            continue
        try:
            url = urljoin(page_url, address)
        except ValueError:
            continue
        name = clean_name(title)
        if url not in images or images[url].title is None:
            images[url] = MenuImage(url, name if is_name(name) else None)
    return list(images.values())[:MAX_IMAGES]
