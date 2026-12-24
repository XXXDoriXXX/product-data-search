import copy
import html
import json
import re
from collections.abc import Iterable, Iterator
from typing import Any, NamedTuple
from urllib.parse import urljoin

from lxml import html as lxml_html
from lxml.html import HtmlElement

from pds.domain import ExtractedRecord, OfferData, ReviewData, SpecItem
from pds.extract.values import availability_from, currency_from, image_address, parse_date, parse_price
from pds.registry import domain_of

PRODUCT_TYPES = frozenset({"product", "productmodel", "individualproduct", "productgroup"})
ARTICLE_TYPES = frozenset({"article", "newsarticle", "blogposting", "techarticle", "webpage"})
_REMOVED_TAGS = ("script", "style", "noscript", "svg", "template", "iframe")
_SPEC_CONTAINER_RE = re.compile(r"spec|charact|характ|param|feature|attribute|properties|tech", re.I)
_SPEC_HEADING_RE = re.compile(
    r"характеристик|specification|параметр|технічні дані|tech\s*specs|technical", re.I
)
_FILTER_OR_MENU_RE = re.compile(r"filter|facet|menu", re.I)
_LISTING_COUNT_RE = re.compile(r"\(\d+\)")
_LETTER_RE = re.compile(r"[^\W\d_]")
_FRAME_TAGS = frozenset({"nav", "header", "footer"})
_NESTED_LIST = "./descendant::*[self::dl or self::ul or self::ol or self::table]"
_LINK_OR_FIELD = "./descendant-or-self::*[self::a or self::input or self::select]"
_LABEL_TEXT = ".//text()[not(ancestor::button)]"
_VALUE_TEXT = ".//text()[not(ancestor::label or ancestor::button)]"
_CROSSED_OUT_PRICE_TYPES = frozenset({"listprice", "strikethroughprice", "srp", "msrp"})
MAX_PAGE_TEXT = 20000


def parse_html(html: str) -> HtmlElement | None:
    if not html or not html.strip():
        return None
    try:
        tree: HtmlElement = lxml_html.fromstring(html)
    except (ValueError, lxml_html.etree.ParserError):
        return None
    return tree


def _types(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type")
    values = raw if isinstance(raw, list) else [raw]
    return {str(v).rsplit("/", 1)[-1].lower() for v in values if v}


def _walk(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        for item in value:
            yield from _walk(item)
    elif isinstance(value, dict):
        yield value
        for key in ("@graph", "mainEntity", "itemListElement", "hasVariant"):
            if key in value:
                yield from _walk(value[key])


def _loads_lenient(text: str) -> Any:
    text = text.strip().removeprefix("<!--").removesuffix("-->").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        cleaned = re.sub(r",\s*([}\]])", r"\1", text)
        cleaned = re.sub(r"[\x00-\x1f]", " ", cleaned)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            return None


def json_ld_nodes(tree: HtmlElement) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for script in tree.xpath('//script[contains(translate(@type,"LDJSON","ldjson"),"ld+json")]'):
        data = _loads_lenient(script.text_content() or "")
        if data is not None:
            nodes.extend(_walk(data))
    return nodes


def _text_of(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return _text_of(value.get("name") or value.get("@value") or value.get("value"))
    if isinstance(value, list):
        return _text_of(value[0]) if value else None
    text = str(value).strip()
    return text or None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _offers_from(value: Any, page_url: str) -> list[OfferData]:
    offers: list[OfferData] = []
    for offer in _as_list(value):
        if not isinstance(offer, dict):
            continue
        if "offers" in offer and "aggregateoffer" in _types(offer):
            nested = _offers_from(offer["offers"], page_url)
            if nested:
                offers.extend(nested)
                continue
        price = parse_price(offer.get("price") or offer.get("lowPrice"))
        specs = sorted(
            (s for s in _as_list(offer.get("priceSpecification")) if isinstance(s, dict)),
            key=_is_crossed_out,
        )
        spec_currency: Any = None
        for spec in specs:
            if price is None:
                price = parse_price(spec.get("price"))
            if spec_currency is None:
                spec_currency = spec.get("priceCurrency")
        condition = str(offer.get("itemCondition") or "").lower()
        offers.append(
            OfferData(
                price=price,
                currency=currency_from(offer.get("priceCurrency") or spec_currency),
                availability=availability_from(offer.get("availability")),
                shop=_text_of(offer.get("seller")),
                condition="used" if "used" in condition or "refurbished" in condition else "new",
                url=_text_of(offer.get("url")) or page_url,
                snippet=json.dumps(
                    {k: offer.get(k) for k in ("price", "priceCurrency", "availability", "itemCondition")},
                    ensure_ascii=False,
                )[:500],
            )
        )
    return offers


def _is_crossed_out(price: dict[str, Any]) -> bool:
    return str(price.get("priceType") or "").rsplit("/", 1)[-1].lower() in _CROSSED_OUT_PRICE_TYPES


def _reviews_from(value: Any) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for review in _as_list(value):
        if not isinstance(review, dict):
            continue
        body = _text_of(review.get("reviewBody") or review.get("description"))
        body = html.unescape(body) if body else body
        if not body:
            continue
        rating = _dict(review.get("reviewRating"))
        reviews.append(
            ReviewData(
                text=body,
                rating=_float(rating.get("ratingValue")),
                best_rating=_float(rating.get("bestRating")) or 5.0,
                published_at=parse_date(review.get("datePublished")),
            )
        )
    return reviews


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _float(value: Any) -> float | None:
    try:
        return float(str(value).replace(",", ".")) if value not in (None, "") else None
    except ValueError:
        return None


def record_from_json_ld(tree: HtmlElement, url: str) -> ExtractedRecord | None:
    nodes = json_ld_nodes(tree)
    products = [n for n in nodes if _types(n) & PRODUCT_TYPES]
    if not products:
        return None
    product = max(products, key=lambda p: len(p))
    specs = []
    for prop in _as_list(product.get("additionalProperty")):
        if isinstance(prop, dict) and prop.get("name") and prop.get("value") not in (None, ""):
            value = str(_text_of(prop.get("value")) or "")
            unit = _text_of(prop.get("unitText")) or ""
            specs.append(
                SpecItem(
                    label=str(prop["name"]),
                    value=f"{value} {unit}".strip(),
                    snippet=json.dumps(prop, ensure_ascii=False)[:300],
                )
            )
    gtins = [
        str(product[k])
        for k in ("gtin", "gtin13", "gtin12", "gtin8", "gtin14", "ean", "isbn")
        if product.get(k)
    ]
    identifiers = [s for s in (_text_of(product.get("mpn")), _text_of(product.get("model"))) if s]
    model_strings = [s for s in identifiers if not s.replace(" ", "").isdigit()]
    gtins += [s for s in identifiers if s.replace(" ", "").isdigit()]
    rating = _dict(product.get("aggregateRating"))
    return ExtractedRecord(
        url=url,
        domain=domain_of(url),
        extractor="json_ld",
        title=_text_of(product.get("name")),
        brand=_text_of(product.get("brand")) or _text_of(product.get("manufacturer")),
        model_strings=model_strings,
        gtins=gtins,
        breadcrumbs=breadcrumbs_from_json_ld(nodes),
        specs=specs,
        offers=_offers_from(product.get("offers"), url),
        reviews=_reviews_from(product.get("review")),
        rating_value=_float(rating.get("ratingValue")),
        rating_count=int(_float(rating.get("reviewCount") or rating.get("ratingCount")) or 0) or None,
        description=_text_of(product.get("description")),
        image_url=image_address(product.get("image"), url),
    )


def article_from_json_ld(tree: HtmlElement, url: str) -> ExtractedRecord | None:
    articles = [n for n in json_ld_nodes(tree) if _types(n) & ARTICLE_TYPES]
    if not articles:
        return None
    article = max(articles, key=len)
    return ExtractedRecord(
        url=url,
        domain=domain_of(url),
        extractor="html",
        title=_text_of(article.get("headline")) or _text_of(article.get("name")),
        description=_text_of(article.get("description")),
        image_url=image_address(article.get("image"), url),
    )


def page_breadcrumbs(tree: HtmlElement) -> list[str]:
    return breadcrumbs_from_json_ld(json_ld_nodes(tree)) or _breadcrumbs_from_microdata(tree)


def breadcrumbs_from_json_ld(nodes: list[dict[str, Any]]) -> list[str]:
    for node in nodes:
        if "breadcrumblist" in _types(node):
            items = sorted(
                (i for i in _as_list(node.get("itemListElement")) if isinstance(i, dict)),
                key=lambda i: int(_float(i.get("position")) or 0),
            )
            names = [_text_of(i.get("name")) or _text_of(i.get("item")) for i in items]
            return [n for n in names if n and not n.startswith("http")]
    return []


def _itemprop(element: HtmlElement, name: str) -> list[HtmlElement]:
    return [
        e
        for e in element.xpath(f'.//*[contains(concat(" ", normalize-space(@itemprop), " "), " {name} ")]')
        if _nearest_scope(e) is element
    ]


def _nearest_scope(element: HtmlElement) -> HtmlElement | None:
    parent = element.getparent()
    while parent is not None and parent.get("itemscope") is None:
        parent = parent.getparent()
    return parent


def _prop_value(element: HtmlElement) -> str:
    for attr in ("content", "value", "datetime"):
        if element.get(attr):
            return str(element.get(attr)).strip()
    if element.tag in ("a", "link") and element.get("href"):
        return str(element.get("href")).strip()
    if element.tag in ("img", "meta") and element.get("src"):
        return str(element.get("src")).strip()
    return " ".join(element.text_content().split())


def _breadcrumbs_from_microdata(tree: HtmlElement) -> list[str]:
    for scope in tree.xpath("//*[@itemscope][@itemtype]"):
        if scope.get("itemtype", "").rsplit("/", 1)[-1].lower() != "breadcrumblist":
            continue
        names: list[str] = []
        for item in _itemprop(scope, "itemListElement"):
            found = _itemprop(item, "name")
            name = _prop_value(found[0]) if found else _prop_value(item)
            if name and not name.startswith("http"):
                names.append(name)
        if names:
            return names
    return []


def _microdata_reviews(product: HtmlElement) -> list[ReviewData]:
    reviews: list[ReviewData] = []
    for node in _itemprop(product, "review"):
        bodies = _itemprop(node, "reviewBody") or _itemprop(node, "description")
        text = _prop_value(bodies[0]) if bodies else ""
        if not text:
            continue
        rating_nodes = _itemprop(node, "reviewRating")
        rating_val: float | None = None
        best_val = 5.0
        if rating_nodes:
            rv = _itemprop(rating_nodes[0], "ratingValue")
            bv = _itemprop(rating_nodes[0], "bestRating")
            rating_val = _float(_prop_value(rv[0])) if rv else None
            best_val = _float(_prop_value(bv[0])) or 5.0 if bv else 5.0
        dates = _itemprop(node, "datePublished")
        reviews.append(
            ReviewData(
                text=text,
                rating=rating_val,
                best_rating=best_val,
                published_at=parse_date(_prop_value(dates[0])) if dates else None,
            )
        )
    return reviews


def record_from_microdata(tree: HtmlElement, url: str) -> ExtractedRecord | None:
    scopes = [
        e
        for e in tree.xpath("//*[@itemscope][@itemtype]")
        if e.get("itemtype", "").rsplit("/", 1)[-1].lower() in PRODUCT_TYPES
    ]
    if not scopes:
        return None
    product = scopes[0]

    def first(name: str, scope: HtmlElement = product) -> str | None:
        found = _itemprop(scope, name)
        return _prop_value(found[0]) if found else None

    offers: list[OfferData] = []
    for offer in _itemprop(product, "offers"):
        offers.append(
            OfferData(
                price=parse_price(first("price", offer) or first("lowPrice", offer)),
                currency=currency_from(first("priceCurrency", offer)),
                availability=availability_from(first("availability", offer)),
                url=url,
                snippet=" ".join(offer.text_content().split())[:300],
            )
        )
    specs = []
    for prop in _itemprop(product, "additionalProperty"):
        name, value = first("name", prop), first("value", prop)
        if name and value:
            specs.append(SpecItem(label=name, value=value, snippet=f"{name}: {value}"[:300]))
    brand_nodes = _itemprop(product, "brand")
    brand = None
    if brand_nodes:
        brand = (
            first("name", brand_nodes[0])
            if brand_nodes[0].get("itemscope") is not None
            else _prop_value(brand_nodes[0])
        )
    rating_nodes = _itemprop(product, "aggregateRating")
    rating_val = _float(first("ratingValue", rating_nodes[0])) if rating_nodes else None
    rating_cnt = (
        int(_float(first("reviewCount", rating_nodes[0]) or first("ratingCount", rating_nodes[0])) or 0)
        or None
        if rating_nodes
        else None
    )
    return ExtractedRecord(
        url=url,
        domain=domain_of(url),
        extractor="microdata",
        title=first("name"),
        brand=brand,
        model_strings=[s for s in (first("mpn"), first("model")) if s and not s.replace(" ", "").isdigit()],
        gtins=[s for s in (first("gtin13"), first("gtin"), first("gtin12"), first("gtin8")) if s],
        breadcrumbs=_breadcrumbs_from_microdata(tree),
        specs=specs,
        offers=offers,
        reviews=_microdata_reviews(product),
        rating_value=rating_val,
        rating_count=rating_cnt,
        description=first("description"),
        image_url=image_address(first("image"), url),
    )


def _meta(tree: HtmlElement, *names: str) -> str | None:
    for name in names:
        found = tree.xpath(f'//meta[@property="{name}" or @name="{name}"]/@content')
        if found:
            value = str(found[0]).strip()
            if value:
                return value
    return None


def record_from_opengraph(tree: HtmlElement, url: str) -> ExtractedRecord | None:
    raw_price = _meta(tree, "product:price:amount", "og:price:amount")
    raw_currency = _meta(tree, "product:price:currency", "og:price:currency")
    raw_avail = _meta(tree, "product:availability", "og:availability")
    brand = _meta(tree, "product:brand", "og:brand")
    price = parse_price(raw_price)
    if price is None and brand is None and raw_avail is None:
        return None
    offers = []
    if price is not None or raw_avail is not None:
        offers.append(
            OfferData(
                price=price,
                currency=currency_from(raw_currency),
                availability=availability_from(raw_avail),
                url=url,
                snippet=f"og price={raw_price}; availability={raw_avail}"[:300],
            )
        )
    return ExtractedRecord(
        url=url,
        domain=domain_of(url),
        extractor="opengraph",
        brand=brand,
        offers=offers,
        description=_meta(tree, "og:description", "description"),
        image_url=page_image(tree, url),
    )


def page_title(tree: HtmlElement) -> str | None:
    for xpath in ("//h1", '//meta[@property="og:title"]/@content', "//title"):
        found = tree.xpath(xpath)
        if found:
            value = found[0] if isinstance(found[0], str) else found[0].text_content()
            text = " ".join(str(value).split())
            if text:
                return text
    return None


def drop_boilerplate(tree: HtmlElement, tags: Iterable[str]) -> None:
    content: set[HtmlElement] = set()
    for text in tree.xpath("//text()[normalize-space()][ancestor::h1 or ancestor::main]"):
        inside = text.getparent()
        if text.is_tail:
            inside = inside.getparent()
        while inside is not None and inside not in content:
            content.add(inside)
            inside = inside.getparent()
    for tag in tags:
        for element in tree.xpath(f"//{tag}"):
            if element not in content:
                element.drop_tree()


def page_image(tree: HtmlElement, url: str) -> str | None:
    for xpath in (
        '//meta[@property="og:image"]/@content',
        '//meta[@name="twitter:image"]/@content',
        '//meta[@property="twitter:image"]/@content',
        '//link[@rel="image_src"]/@href',
    ):
        found = image_address(tree.xpath(xpath), url)
        if found is not None:
            return found
    return None


def visible_text(tree: HtmlElement, limit: int = MAX_PAGE_TEXT) -> str:
    clone: HtmlElement = copy.deepcopy(tree)
    for tag in _REMOVED_TAGS:
        for element in clone.xpath(f"//{tag}"):
            element.drop_tree()
    drop_boilerplate(clone, ("header", "footer", "nav"))
    return " ".join(clone.text_content().split())[:limit]


def spec_tables(tree: HtmlElement) -> list[SpecItem]:
    items: list[SpecItem] = []
    containers = [
        e
        for e in tree.xpath("//*[@class or @id]")
        if _SPEC_CONTAINER_RE.search(f"{e.get('class', '')} {e.get('id', '')}")
    ]
    for heading in tree.xpath("//h2|//h3|//h4"):
        if _SPEC_HEADING_RE.search(heading.text_content() or ""):
            sibling = heading.getnext()
            if sibling is not None:
                containers.append(sibling)
    seen: set[tuple[str, str]] = set()
    for container in containers:
        for row in container.xpath(".//tr"):
            cells = [" ".join(c.text_content().split()) for c in row.xpath("./th|./td")]
            _add_pair(items, seen, cells, row)
        for dl in container.xpath(".//dl"):
            for term in dl.xpath("./dt"):
                definition = term.getnext()
                if definition is not None and definition.tag == "dd":
                    cells = [
                        " ".join(term.text_content().split()),
                        " ".join(definition.text_content().split()),
                    ]
                    _add_pair(items, seen, cells, term)
    inside = set(containers)
    around_h1 = {parent for h1 in tree.iter("h1") for parent in h1.iterancestors()}
    for li in tree.iter("li") if inside else ():
        if _is_spec_place(li, inside, around_h1):
            _add_pair(items, seen, _list_pair(li), li)
    return items


def _is_spec_place(li: HtmlElement, containers: set[HtmlElement], around_h1: set[HtmlElement]) -> bool:
    in_container = False
    for element in (li, *li.iterancestors()):
        if element.tag in _FRAME_TAGS and element not in around_h1:
            return False
        if in_container:
            continue
        if _FILTER_OR_MENU_RE.search(f"{element.get('class', '')} {element.get('id', '')}"):
            return False
        in_container = element is not li and element in containers
    return in_container


def _list_pair(li: HtmlElement) -> list[str]:
    children = [child for child in li if isinstance(child.tag, str)]
    if len(children) != 2 or li.xpath(_NESTED_LIST) or children[0].xpath(_LINK_OR_FIELD):
        return []
    label = " ".join(" ".join(children[0].xpath(_LABEL_TEXT)).split())
    value = " ".join(" ".join(children[1].xpath(_VALUE_TEXT)).split())
    if not _LETTER_RE.search(label) or _LISTING_COUNT_RE.fullmatch(value):
        return []
    return [label, value]


def _add_pair(items: list[SpecItem], seen: set[tuple[str, str]], cells: list[str], node: HtmlElement) -> None:
    if len(cells) != 2 or not cells[0] or not cells[1]:
        return
    label, value = cells[0].strip(" :"), cells[1]
    if len(label) > 80 or len(value) > 300 or (label, value) in seen:
        return
    seen.add((label, value))
    items.append(SpecItem(label=label, value=value, snippet=f"{label}: {value}"))


def merge_records(primary: ExtractedRecord, *others: ExtractedRecord | None) -> ExtractedRecord:
    merged = primary.model_copy(deep=True)
    for other in others:
        if other is None:
            continue
        merged.title = merged.title or other.title
        merged.brand = merged.brand or other.brand
        merged.model_strings = list(dict.fromkeys([*merged.model_strings, *other.model_strings]))
        merged.gtins = list(dict.fromkeys([*merged.gtins, *other.gtins]))
        merged.breadcrumbs = merged.breadcrumbs or other.breadcrumbs
        labels = {s.label.lower() for s in merged.specs}
        merged.specs.extend(s for s in other.specs if s.label.lower() not in labels)
        merged.offers = merged.offers or other.offers
        merged.reviews = merged.reviews or other.reviews
        merged.rating_value = merged.rating_value or other.rating_value
        merged.rating_count = merged.rating_count or other.rating_count
        merged.description = merged.description or other.description
        merged.image_url = merged.image_url or other.image_url
        merged.page_text = merged.page_text or other.page_text
    return merged


class ListedProduct(NamedTuple):
    name: str
    url: str
    offer: OfferData | None
    rating: float | None = None
    rating_count: int | None = None
    brand: str = ""
    image_url: str | None = None


def product_listings(tree: HtmlElement, url: str) -> list[ListedProduct]:
    found: list[ListedProduct] = []
    seen: set[str] = set()
    nodes = json_ld_nodes(tree)
    nodes += [n["item"] for n in nodes if isinstance(n.get("item"), dict)]
    for node in nodes:
        if not _types(node) & PRODUCT_TYPES:
            continue
        name = _text_of(node.get("name"))
        if not name:
            continue
        raw_offers = _dict(node.get("offers"))
        if "aggregateoffer" in _types(raw_offers) and int(_float(raw_offers.get("offerCount")) or 0) > 1:
            continue
        name = html.unescape(name)
        offers = _offers_from(node.get("offers"), url)
        offer = offers[0] if offers else None
        link = _text_of(node.get("url")) or (offer.url if offer and offer.url else None) or url
        link = urljoin(url, link)
        if link in seen and link != url:
            continue
        seen.add(link)
        rating = _dict(node.get("aggregateRating"))
        count = _float(rating.get("reviewCount") or rating.get("ratingCount"))
        found.append(
            ListedProduct(
                name=name,
                url=link,
                offer=offer,
                rating=_float(rating.get("ratingValue")),
                rating_count=int(count) if count else None,
                brand=_text_of(node.get("brand")) or "",
                image_url=image_address(node.get("image"), url),
            )
        )
    if not found:
        microdata = record_from_microdata(tree, url)
        if microdata is not None and microdata.title:
            found.append(
                ListedProduct(
                    microdata.title,
                    url,
                    microdata.offers[0] if microdata.offers else None,
                    image_url=microdata.image_url,
                )
            )
    return found
