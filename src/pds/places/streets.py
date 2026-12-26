import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from typing import Any

LATIN_RE = re.compile(r"[A-Za-z]{3}")
CYRILLIC_RE = re.compile(r"[а-яіїєґ]{3}", re.I)
HOUSE_RE = re.compile(r"\d+\s?[a-zа-яіїєґ]?(?:/\d+)?", re.I)
COUNTRY_ONLY = frozenset({"ukraine", "україна", "украина"})
LETTERS = {
    **dict(zip("абвгґдезийіїклмнопрстуф", "abvhgdeziiiiklmnoprstuf", strict=True)),
    **{"х": "kh", "ц": "ts", "щ": "shch", "ч": "ch", "ш": "sh", "ж": "zh", "є": "ie", "ю": "iu", "я": "ia"},
}
KINDS = {
    "вулиця": ("вул", "st", "str", "street", "vul", "vulytsya", "vulytsia"),
    "проспект": ("просп", "ave", "avenue", "prospekt"),
    "бульвар": ("бульв", "blvd", "boulevard", "bulvar"),
    "площа": ("пл", "sq", "square", "ploshcha"),
    "провулок": ("пров", "ln", "lane", "provulok"),
    "шосе": ("hwy", "highway", "shose"),
    "майдан": ("maidan", "maydan"),
    "набережна": ("embankment", "naberezhna"),
}
KIND_OF = {word: kind for kind, short in KINDS.items() for word in (kind, *short)}

Key = tuple[str | None, frozenset[str]]


def _sound(word: str) -> str:
    latin = "".join(LETTERS.get(letter, letter) for letter in word.lower())
    return re.sub(r"[iyj]+", "i", re.sub(r"[^a-z0-9]", "", latin))


def _key(street: str) -> Key:
    kind, own = None, []
    for word in street.split():
        known = KIND_OF.get(word.lower().strip(".,"))
        if known and kind is None:
            kind = known
        else:
            own.append(_sound(word))
    return kind, frozenset(filter(None, own))


class Streets:
    def __init__(self, names: Iterable[tuple[str, int]]) -> None:
        written: defaultdict[Key, Counter[str]] = defaultdict(Counter)
        for name, times in names:
            if CYRILLIC_RE.search(name):
                written[_key(name)][name] += times
        self._names = {key: names.most_common(1)[0][0] for key, names in written.items() if all(key)}

    def in_ukrainian(self, address: str) -> str | None:
        if address.strip().lower() in COUNTRY_ONLY:
            return None
        if CYRILLIC_RE.search(address) or not LATIN_RE.search(address):
            return address
        parts = [part.strip() for part in address.split(",")]
        for place, part in enumerate(parts):
            if name := self._names.get(_key(part)):
                return ", ".join([*parts[:place], name, *parts[place + 1 :]])
            house, _, street = part.partition(" ")
            if HOUSE_RE.fullmatch(house) and (name := self._names.get(_key(street))):
                return ", ".join([*parts[:place], name, house, *parts[place + 1 :]])
        return address


def with_ukrainian_streets(places: Iterable[dict[str, Any]], streets: Streets) -> Iterator[dict[str, Any]]:
    for place in places:
        tags = dict(place["tags"])
        address = streets.in_ukrainian(tags.pop("addr:full", "")) if "addr:full" in tags else None
        yield {**place, "tags": {**tags, **({"addr:full": address} if address else {})}}
