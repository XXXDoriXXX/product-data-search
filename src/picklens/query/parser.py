import re
from dataclasses import dataclass

from picklens.domain import Intent
from picklens.identity.normalizer import ModelId, compact, normalize_model
from picklens.identity.rules import BrandCatalog, get_brand_catalog

_INTENT_PATTERNS: list[tuple[Intent, re.Pattern[str]]] = [
    (Intent.USED, re.compile(r"\bб\s*/\s*у\b|\bбу\b|вживан|\bolx\b|олх|з рук|уживан|\bused\b", re.I)),
    (Intent.REVIEWS, re.compile(r"відгук|отзыв|review|думки власник", re.I)),
    (
        Intent.OFFERS,
        re.compile(r"ціна|цін[иу]|цена|коштує|стоит|вартіст|наявн|наличи|де є|де купити|купити|price", re.I),
    ),
    (Intent.SPECS, re.compile(r"характеристик|параметр|специфікац|specs?|розмір|габарит", re.I)),
]
_IN_STOCK_RE = re.compile(r"в\s+наявност|є\s+в\s+наявност|в\s+наличии|наявн", re.I)

CITIES = {
    "Київ": ["київ", "киев", "kyiv", "kiev"],
    "Львів": ["львів", "львов", "lviv"],
    "Харків": ["харків", "харьков", "kharkiv"],
    "Одеса": ["одеса", "одесса", "odesa", "odessa"],
    "Дніпро": ["дніпро", "днепр", "dnipro"],
    "Запоріжжя": ["запоріжжя", "запорожье", "zaporizhzhia"],
    "Вінниця": ["вінниця", "винница", "vinnytsia"],
    "Полтава": ["полтава", "poltava"],
    "Івано-Франківськ": ["івано-франківськ", "ивано-франковск", "ivano-frankivsk"],
    "Тернопіль": ["тернопіль", "тернополь", "ternopil"],
    "Чернігів": ["чернігів", "чернигов", "chernihiv"],
    "Житомир": ["житомир", "zhytomyr"],
    "Рівне": ["рівне", "ровно", "rivne"],
    "Луцьк": ["луцьк", "луцк", "lutsk"],
    "Ужгород": ["ужгород", "uzhhorod"],
    "Черкаси": ["черкаси", "черкассы", "cherkasy"],
    "Хмельницький": ["хмельницький", "хмельницкий", "khmelnytskyi"],
    "Суми": ["суми", "сумы", "sumy"],
    "Миколаїв": ["миколаїв", "николаев", "mykolaiv"],
    "Кропивницький": ["кропивницький", "кропивницкий", "kropyvnytskyi"],
    "Чернівці": ["чернівці", "черновцы", "chernivtsi"],
}

_STOPWORDS = {
    "характеристики",
    "характеристика",
    "ціна",
    "цена",
    "відгуки",
    "отзывы",
    "купити",
    "купить",
    "де",
    "є",
    "в",
    "у",
    "на",
    "і",
    "й",
    "та",
    "за",
    "якою",
    "ціною",
    "скільки",
    "коштує",
    "наявності",
    "наявність",
    "наличии",
    "б/у",
    "бу",
    "olx",
    "вживана",
    "вживаний",
    "холодильник",
    "пральна",
    "машина",
    "посудомийна",
    "сушильна",
    "плита",
    "духова",
    "шафа",
    "варильна",
    "поверхня",
    "витяжка",
    "мікрохвильова",
    "піч",
    "морозильна",
    "камера",
    "бойлер",
    "кондиціонер",
    "стиральная",
    "посудомоечная",
    "холодильники",
}
_TOKEN_RE = re.compile(r"[0-9A-Za-zА-Яа-яІіЇїЄєҐґ][0-9A-Za-zА-Яа-яІіЇїЄєҐґ\-\./()]*")


@dataclass(frozen=True)
class ParsedQuery:
    raw: str
    brand: str | None
    model: ModelId | None
    intent: Intent
    city: str | None
    in_stock: bool


def detect_intent(text: str) -> Intent:
    for intent, pattern in _INTENT_PATTERNS:
        if pattern.search(text):
            return intent
    return Intent.ALL


def detect_city(text: str) -> str | None:
    lowered = text.lower()
    for city, aliases in CITIES.items():
        if any(re.search(rf"(?<![а-яіїєґa-z]){re.escape(a)}", lowered) for a in aliases):
            return city
    return None


def _find_brand(text: str, catalog: BrandCatalog) -> tuple[str | None, tuple[int, int] | None]:
    lowered = text.lower()
    best: tuple[str, tuple[int, int]] | None = None
    for brand, aliases in catalog.aliases_by_brand.items():
        for alias in aliases:
            m = re.search(rf"(?<![\wа-яіїєґ]){re.escape(alias)}(?![\wа-яіїєґ])", lowered)
            if m and (best is None or (m.end() - m.start()) > (best[1][1] - best[1][0])):
                best = (brand, m.span())
    if best is None:
        return None, None
    return best[0], best[1]


def _is_model_token(token: str) -> bool:
    return bool(re.search(r"\d", token)) or (token.isupper() and len(token) <= 4) or token.startswith("(")


def extract_model_string(text: str) -> str | None:
    tokens = [m.group(0) for m in _TOKEN_RE.finditer(text)]
    runs: list[list[str]] = []
    current: list[str] = []
    for index, token in enumerate(tokens):
        lowered = token.lower().strip(".,")
        if lowered in _STOPWORDS or detect_city(lowered):
            if current:
                runs.append(current)
            current = []
            continue
        next_token = tokens[index + 1] if index + 1 < len(tokens) else ""
        letter_prefix = bool(re.fullmatch(r"[A-Z]{2,8}", token)) and bool(re.search(r"\d", next_token))
        if _is_model_token(token) or letter_prefix or (current and re.fullmatch(r"[A-Z]{1,4}", token)):
            current.append(token)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    candidates = [r for r in runs if any(re.search(r"\d", t) for t in r)]
    if not candidates:
        return None
    best = max(candidates, key=lambda r: len(compact("".join(r))))
    return " ".join(best).strip(" ,.")


def parse_query(text: str, catalog: BrandCatalog | None = None) -> ParsedQuery:
    catalog = catalog or get_brand_catalog()
    brand, span = _find_brand(text, catalog)
    remainder = text if span is None else text[: span[0]] + " " + text[span[1] :]
    model_string = extract_model_string(remainder)
    model = normalize_model(model_string, brand, catalog) if model_string else None
    return ParsedQuery(
        raw=text,
        brand=brand,
        model=model if model and model.core else None,
        intent=detect_intent(text),
        city=detect_city(text),
        in_stock=bool(_IN_STOCK_RE.search(text)),
    )
