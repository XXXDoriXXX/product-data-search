import re

from lxml import html as lxml_html
from lxml.html import HtmlElement
from markdownify import markdownify

from picklens.extract.structured import parse_html

_DROP_TAGS = (
    "script",
    "style",
    "noscript",
    "svg",
    "template",
    "iframe",
    "form",
    "button",
    "select",
    "input",
    "picture",
    "img",
    "video",
    "canvas",
)
_BOILERPLATE_TAGS = ("nav", "footer", "header", "aside")
_RELEVANT_ATTR_RE = re.compile(
    r"spec|charact|характ|param|feature|attribute|propert|price|цін|availab|stock|наявн|review|відгук|product-info|"
    r"product__info|breadcrumb",
    re.I,
)
_RELEVANT_TEXT_RE = re.compile(r"характеристик|ціна|грн|₴|наявн|відгук|гарант|specification", re.I)
DEFAULT_LIMIT = 12000
PERSONAL_DATA_XPATH = (
    "//*[@itemprop='author' or contains(@data-testid, 'seller') or contains(@data-testid, 'user-profile')"
    " or contains(@data-testid, 'member-since') or contains(@data-testid, 'phone')"
    " or contains(@data-testid, 'chat-button')]"
)


def clean_tree(tree: HtmlElement) -> HtmlElement:
    clone: HtmlElement = lxml_html.fromstring(lxml_html.tostring(tree))
    for tag in (*_DROP_TAGS, *_BOILERPLATE_TAGS):
        for element in clone.xpath(f"//{tag}"):
            element.drop_tree()
    for element in clone.xpath(PERSONAL_DATA_XPATH):
        element.drop_tree()
    for element in clone.xpath("//comment()"):
        parent = element.getparent()
        if parent is not None:
            parent.remove(element)
    return clone


def to_markdown(fragment: HtmlElement) -> str:
    text = markdownify(lxml_html.tostring(fragment, encoding="unicode"), heading_style="ATX", strip=["a"])
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def _relevant_fragments(tree: HtmlElement) -> list[HtmlElement]:
    fragments: list[HtmlElement] = []
    for element in tree.xpath("//h1|//table|//dl"):
        fragments.append(element)
    for element in tree.xpath("//*[@class or @id or @itemprop]"):
        marker = f"{element.get('class', '')} {element.get('id', '')} {element.get('itemprop', '')}"
        if _RELEVANT_ATTR_RE.search(marker):
            fragments.append(element)
    for heading in tree.xpath("//h2|//h3"):
        if _RELEVANT_TEXT_RE.search(heading.text_content() or ""):
            fragments.append(heading)
            sibling = heading.getnext()
            if sibling is not None:
                fragments.append(sibling)
    unique: list[HtmlElement] = []
    for fragment in fragments:
        if any(fragment is u or _is_ancestor(u, fragment) for u in unique):
            continue
        unique = [u for u in unique if not _is_ancestor(fragment, u)]
        unique.append(fragment)
    return sorted(unique, key=lambda e: e.sourceline or 0)


def _is_ancestor(ancestor: HtmlElement, element: HtmlElement) -> bool:
    parent = element.getparent()
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.getparent()
    return False


def relevant_markdown(html: str, limit: int = DEFAULT_LIMIT) -> str:
    tree = parse_html(html)
    if tree is None:
        return ""
    cleaned = clean_tree(tree)
    title = " ".join((cleaned.findtext(".//title") or "").split())
    parts = [f"# {title}"] if title else []
    for fragment in _relevant_fragments(cleaned):
        chunk = to_markdown(fragment)
        if chunk and chunk not in parts:
            parts.append(chunk)
    text = "\n\n".join(parts)
    if len(text) < 500:
        body = cleaned.find(".//body")
        text = to_markdown(body if body is not None else cleaned)
    return text[:limit]


def page_markdown(html: str, limit: int = DEFAULT_LIMIT) -> str:
    tree = parse_html(html)
    if tree is None:
        return ""
    cleaned = clean_tree(tree)
    title = " ".join((cleaned.findtext(".//title") or "").split())
    body = cleaned.find(".//body")
    text = to_markdown(body if body is not None else cleaned)
    return (f"# {title}\n\n{text}" if title else text)[:limit]
