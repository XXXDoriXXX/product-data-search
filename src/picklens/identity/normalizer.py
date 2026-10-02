import re
from dataclasses import dataclass
from functools import lru_cache

from picklens.identity.rules import BrandCatalog, BrandRules, get_brand_catalog

CYRILLIC_LOOKALIKES = {
    "А": "A",
    "В": "B",
    "Е": "E",
    "К": "K",
    "М": "M",
    "Н": "H",
    "О": "O",
    "Р": "P",
    "С": "C",
    "Т": "T",
    "Х": "X",
    "І": "I",
}
_FOLD_TABLE = str.maketrans(CYRILLIC_LOOKALIKES)
_SEPARATORS_RE = re.compile(r"[\s\-\. _‐-―]+")
_NON_MODEL_CHARS_RE = re.compile(r"[^0-9A-ZА-ЯІЇЄҐ]")
_PAREN_SUFFIX_RE = re.compile(r"\(([^()]{1,12})\)\s*$")
_WORD_CHARS = "0-9A-Za-zА-Яа-яІіЇїЄєҐґ"
MIN_CORE_LENGTH = 4
MIN_BRANDED_CORE_LENGTH = 3


def fold(text: str) -> str:
    return text.upper().translate(_FOLD_TABLE)


def compact(text: str) -> str:
    return _NON_MODEL_CHARS_RE.sub("", _SEPARATORS_RE.sub("", fold(text)))


@dataclass(frozen=True)
class ModelId:
    brand: str | None
    core: str
    suffix: str | None
    raw: str

    @property
    def full(self) -> str:
        return f"{self.core}/{self.suffix}" if self.suffix else self.core

    @property
    def canonical_id(self) -> str:
        brand = (self.brand or "unknown").lower().replace(" ", "-")
        return f"{brand}:{self.core}"


def _split_explicit_suffix(text: str, rules: BrandRules) -> tuple[str, str | None]:
    paren = _PAREN_SUFFIX_RE.search(text)
    if paren:
        return text[: paren.start()], paren.group(1)
    for separator in rules.suffix_separators:
        if separator in text:
            head, tail = text.split(separator, 1)
            if compact(head) and compact(tail):
                return head, tail
    return text, None


def _split_glued_tail(core: str, rules: BrandRules) -> tuple[str, str | None]:
    for tail in rules.glued_tails:
        if core.endswith(tail) and len(core) - len(tail) >= MIN_CORE_LENGTH:
            return core[: -len(tail)], tail
    return core, None


def normalize_model(raw: str, brand: str | None = None, catalog: BrandCatalog | None = None) -> ModelId:
    catalog = catalog or get_brand_catalog()
    canonical_brand = catalog.canonical(brand) or brand
    rules = catalog.rules_for(canonical_brand)
    head, suffix_raw = _split_explicit_suffix(fold(raw).strip(), rules)
    core = compact(head)
    suffix = compact(suffix_raw) if suffix_raw else None
    if not suffix:
        core, suffix = _split_glued_tail(core, rules)
    return ModelId(brand=canonical_brand, core=core, suffix=suffix or None, raw=raw)


@dataclass(frozen=True)
class TextMatch:
    suffix: str | None
    start: int
    end: int
    matched: str


def _char_class(char: str) -> str:
    if char.isdigit():
        return char
    variants = {char, char.lower()}
    for cyr, lat in CYRILLIC_LOOKALIKES.items():
        if lat == char:
            variants.update({cyr, cyr.lower()})
    return "[" + "".join(sorted(re.escape(v) for v in variants)) + "]"


@lru_cache(maxsize=512)
def _core_pattern(core: str, tails: tuple[str, ...]) -> re.Pattern[str]:
    separator = r"[\s\-\. _]?"
    body = separator.join(_char_class(c) for c in core)
    tail_alternatives = "|".join(re.escape(t) for t in tails)
    suffix_parts = [
        r"\s*[/\\]\s*(?P<slash>[0-9A-Za-zА-Яа-яІі]{1,8})",
        r"\s*\(\s*(?P<paren>[0-9A-Za-zА-Яа-яІі]{1,8})\s*\)",
        r"\.(?P<dot>[A-Za-z]{5,8})",
    ]
    if tail_alternatives:
        suffix_parts.append(rf"[\s\-]?(?P<tail>{tail_alternatives})")
    suffix = "(?:" + "|".join(suffix_parts) + ")?"
    return re.compile(
        rf"(?<![{_WORD_CHARS}])(?P<core>{body}){suffix}(?![{_WORD_CHARS}])",
        re.IGNORECASE,
    )


def find_model_in_text(model: ModelId, text: str, rules: BrandRules | None = None) -> list[TextMatch]:
    min_length = MIN_BRANDED_CORE_LENGTH if model.brand else MIN_CORE_LENGTH
    if not text or len(model.core) < min_length:
        return []
    rules = rules or get_brand_catalog().rules_for(model.brand)
    pattern = _core_pattern(model.core, rules.glued_tails)
    matches: list[TextMatch] = []
    for m in pattern.finditer(text):
        raw_suffix = m.group("slash") or m.group("paren") or m.group("dot")
        if raw_suffix is None and "tail" in pattern.groupindex:
            raw_suffix = m.group("tail")
        suffix = compact(raw_suffix) if raw_suffix else None
        matches.append(TextMatch(suffix=suffix or None, start=m.start(), end=m.end(), matched=m.group(0)))
    return matches


_UNIT_WORDS = frozenset(
    {"kg", "w", "kw", "kwh", "db", "l", "cm", "mm", "v", "hz", "gb", "tb", "rpm", "mah", "a", "x"}
)
_MODEL_TOKEN_RE = re.compile(rf"(?<![{_WORD_CHARS}])([{_WORD_CHARS}][{_WORD_CHARS}\-\./]{{3,30}})")


def model_like_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for m in _MODEL_TOKEN_RE.finditer(text or ""):
        token = m.group(1).rstrip(".-/")
        head = token.split("/", 1)[0]
        normalized = compact(head)
        letters = sum(c.isalpha() for c in normalized)
        digits = sum(c.isdigit() for c in normalized)
        has_latin = any("a" <= c.lower() <= "z" for c in head)
        letter_part = "".join(c for c in head.lower() if c.isalpha())
        if (
            len(normalized) >= 5
            and letters >= 1
            and digits >= 2
            and has_latin
            and letter_part not in _UNIT_WORDS
        ):
            tokens.append(token)
    return tokens
