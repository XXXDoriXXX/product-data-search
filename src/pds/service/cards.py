import re
from decimal import Decimal

from pydantic import BaseModel, Field

from pds.domain import Listing, PriceKind
from pds.identity.normalizer import compact, normalize_model

MIN_SHOPS_PER_CARD = 2
MIN_CODE_LENGTH = 3
MIN_CODE_DIGITS = 2
MAX_BRAND_WORDS = 2
LATIN_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z&'+]*$")
DIMENSION_RE = re.compile(r"^\d+([xх×*]\d+)+$", re.I)
UNIT_WORDS = frozenset({"см", "мм", "м", "cm", "mm", "кг", "kg"})
WORD_RE = re.compile(r"\S+")


class ProductCard(BaseModel):
    key: str
    brand: str
    model: str
    title: str
    min_price: Decimal | None = None
    max_price: Decimal | None = None
    used_min_price: Decimal | None = None
    shops: int
    rating: float | None = None
    rating_count: int | None = None
    image_url: str | None = None
    offers: list[Listing] = Field(default_factory=list)


def is_model_code(word: str) -> bool:
    if DIMENSION_RE.match(word) or not re.search(r"[A-Za-z]", word):
        return False
    folded = compact(word.split("/", 1)[0])
    digits = sum(c.isdigit() for c in folded)
    return len(folded) >= MIN_CODE_LENGTH and digits >= MIN_CODE_DIGITS and digits < len(folded)


def _is_filler(word: str) -> bool:
    return DIMENSION_RE.match(word) is not None or word.lower().strip(".,") in UNIT_WORDS


def _brand_before(words: list[str]) -> list[str]:
    brand: list[str] = []
    for word in reversed(words):
        if not brand and _is_filler(word):
            continue
        if not LATIN_WORD_RE.match(word) or len(brand) == MAX_BRAND_WORDS:
            break
        brand.insert(0, word)
    return brand


def card_identity(title: str) -> tuple[str, str, str] | None:
    words = WORD_RE.findall(title)
    for index, word in enumerate(words):
        code = word.strip(",;()")
        if not is_model_code(code):
            continue
        brand_words = _brand_before(words[:index])
        if not brand_words and index + 1 < len(words) and LATIN_WORD_RE.match(words[index + 1]):
            brand_words = [words[index + 1]]
        if not brand_words:
            return None
        brand = " ".join(brand_words)
        core = normalize_model(code, brand).core
        return brand, code, f"{re.sub(r'[^a-zа-яіїєґ0-9]', '', brand.lower())}:{core}"
    return None


def _price_order(item: Listing) -> tuple[bool, Decimal]:
    return item.price is None, item.price if item.price is not None else Decimal(0)


def _card(key: str, brand: str, model: str, offers: list[Listing]) -> ProductCard:
    offers = sorted(offers, key=_price_order)
    new_prices = [
        o.price
        for o in offers
        if o.price is not None and o.condition == "new" and o.price_kind == PriceKind.EXACT
    ]
    used_prices = [o.price for o in offers if o.price is not None and o.condition != "new"]
    rated = max(
        (o for o in offers if o.rating is not None and o.rating_count),
        key=lambda o: o.rating_count or 0,
        default=None,
    )
    return ProductCard(
        key=key,
        brand=brand,
        model=model,
        title=min((o.title for o in offers), key=len),
        min_price=min(new_prices, default=None),
        max_price=max(new_prices, default=None),
        used_min_price=min(used_prices, default=None),
        shops=len({o.shop for o in offers}),
        rating=rated.rating if rated else None,
        rating_count=rated.rating_count if rated else None,
        image_url=next((o.image_url for o in offers if o.image_url), None),
        offers=offers,
    )


def group_listings(listings: list[Listing]) -> tuple[list[ProductCard], list[Listing]]:
    groups: dict[str, list[Listing]] = {}
    names: dict[str, tuple[str, str]] = {}
    rest: list[Listing] = []
    for item in listings:
        identity = card_identity(item.title)
        if identity is None:
            rest.append(item)
            continue
        brand, model, key = identity
        groups.setdefault(key, []).append(item)
        if key not in names or (names[key][0].islower() and not brand.islower()):
            names[key] = (brand, model)
    cards: list[ProductCard] = []
    for key, offers in groups.items():
        if len({o.shop for o in offers}) < MIN_SHOPS_PER_CARD:
            rest.extend(offers)
            continue
        cards.append(_card(key, *names[key], offers))
    cards.sort(key=lambda c: (c.min_price is None, c.min_price or Decimal(0), -c.shops))
    return cards, rest
