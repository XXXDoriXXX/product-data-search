import html
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from picklens.config import get_settings
from picklens.identity.normalizer import fold

_NUMBER_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:[   ]\d{3})+|\d+)(?:[.,](\d+))?")
_RANGE_RE = re.compile(r"(\d[\d.,]*)\s*[-–—]\s*(\d[\d\s.,]*)")
UPPER_BOUND_KEYS = frozenset(
    {"spin_speed", "max_load", "dryer_load", "place_settings", "power", "programs_count"}
)
_DIMENSION_SPLIT_RE = re.compile(r"\s*[xх×*]\s*", re.I)
_QUOTE_RE = re.compile(r"[’'`ʼ‘]")
_BREAK_RE = re.compile(r"<br\s*/?>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_YES = {
    "так",
    "є",
    "да",
    "есть",
    "yes",
    "+",
    "true",
    "наявна",
    "присутня",
    "є в наявності",
    "●",
    "✓",
    "✔",
    "•",
}
_NO = {"ні", "немає", "нет", "no", "-", "false", "відсутня", "відсутній", "отсутствует"}


@dataclass(frozen=True)
class AttributeSpec:
    key: str
    kind: str
    unit: str | None
    critical: bool
    identity: bool
    patterns: tuple[re.Pattern[str], ...]


@dataclass(frozen=True)
class Tolerance:
    absolute: float
    relative: float


@dataclass(frozen=True)
class NormalizedValue:
    key: str
    label: str
    value_text: str
    value_num: float | None
    unit: str | None
    raw_value: str


class AttributeCatalog:
    def __init__(self, raw: dict[str, Any]) -> None:
        self.specs: list[AttributeSpec] = [
            AttributeSpec(
                key=item["key"],
                kind=item["kind"],
                unit=item.get("unit"),
                critical=bool(item.get("critical")),
                identity=bool(item.get("identity")),
                patterns=tuple(re.compile(p, re.I) for p in item["patterns"]),
            )
            for item in raw["attributes"]
        ]
        self.by_key = {spec.key: spec for spec in self.specs}
        self.excluded_labels = [re.compile(p, re.I) for p in raw.get("excluded_label_patterns") or []]
        self.unit_aliases: dict[str, list[str]] = {}
        for unit, aliases in raw["units"].items():
            for alias in [unit.lower(), *aliases]:
                self.unit_aliases.setdefault(alias.lower(), []).append(unit)
        self.conversions: dict[str, tuple[str, float]] = {
            unit: (target, float(factor)) for unit, (target, factor) in raw["conversions"].items()
        }
        self.tolerances = {
            unit: Tolerance(float(t.get("absolute", 0)), float(t.get("relative", 0)))
            for unit, t in raw["tolerances"].items()
        }
        alias_pattern = "|".join(re.escape(a) for a in sorted(self.unit_aliases, key=len, reverse=True))
        self._unit_re = re.compile(rf"(?<![а-яіїєґa-z])({alias_pattern})(?![а-яіїєґa-z])", re.I)

    @property
    def critical_keys(self) -> list[str]:
        return [s.key for s in self.specs if s.critical]

    def match_key(self, label: str) -> AttributeSpec | None:
        normalized = normalize_label(label)
        if any(p.search(normalized) for p in self.excluded_labels):
            return None
        for spec in self.specs:
            if any(p.search(normalized) for p in spec.patterns):
                return spec
        return None

    def _unit_in(self, text: str, expected: str | None) -> str | None:
        found = [m.group(1).lower() for m in self._unit_re.finditer(text.lower())]
        for alias in found:
            for unit in self.unit_aliases[alias]:
                if expected is None or unit == expected or self.conversions.get(unit, ("", 0))[0] == expected:
                    return unit
        return None

    def to_base(self, value: float, unit: str | None, expected: str | None) -> tuple[float, str | None]:
        if unit and unit in self.conversions:
            target, factor = self.conversions[unit]
            if expected is None or target == expected:
                return value * factor, target
        return value, unit or expected

    def normalize(self, label: str, raw_value: str) -> list[NormalizedValue]:
        value = strip_markup(raw_value)
        label = strip_markup(label)
        spec = self.match_key(label)
        clean_label = " ".join(label.split()).strip(" :")
        if spec is None:
            return [NormalizedValue(raw_key(clean_label), clean_label, _text(value), None, None, raw_value)]
        if spec.kind == "dimensions":
            return self._dimensions(clean_label, value, raw_value)
        if spec.kind == "number":
            number = parse_number(value)
            bounds = _RANGE_RE.search(value)
            if bounds:
                if spec.key not in UPPER_BOUND_KEYS:
                    return [
                        NormalizedValue(
                            raw_key(clean_label), clean_label, _text(value), None, None, raw_value
                        )
                    ]
                number = parse_number(bounds.group(2))
            if number is None:
                return [
                    NormalizedValue(raw_key(clean_label), clean_label, _text(value), None, None, raw_value)
                ]
            unit = self._unit_in(value, spec.unit) or self._unit_in(clean_label, spec.unit)
            converted, base_unit = self.to_base(number, unit, spec.unit)
            converted = round(converted, 3)
            return [
                NormalizedValue(
                    spec.key, clean_label, _format_number(converted), converted, base_unit, raw_value
                )
            ]
        if spec.kind == "enum":
            normalized = normalize_enum(spec.key, value)
            key = "energy_class_legacy" if spec.key == "energy_class" and "+" in normalized else spec.key
            return [NormalizedValue(key, clean_label, normalized, None, None, raw_value)]
        return [NormalizedValue(spec.key, clean_label, value, None, None, raw_value)]

    def _dimensions(self, label: str, value: str, raw_value: str) -> list[NormalizedValue]:
        order = _dimension_order(label) or _dimension_order(value)
        numbers = [
            parse_number(part) for part in _DIMENSION_SPLIT_RE.split(re.sub(r"[^\d.,xх×* ]", " ", value))
        ]
        values = [n for n in numbers if n is not None]
        unit = self._unit_in(value, "cm") or self._unit_in(label, "cm")
        if order is None or len(values) != 3:
            return [NormalizedValue("dimensions", label, _text(value), None, None, raw_value)]
        result = []
        for key, number in zip(order, values, strict=True):
            converted, base = self.to_base(number, unit, "cm")
            converted = round(converted, 3)
            result.append(NormalizedValue(key, label, _format_number(converted), converted, base, raw_value))
        return result

    def tolerance(self, unit: str | None) -> Tolerance:
        return self.tolerances.get(unit or "", Tolerance(0.0, 0.0))

    def numbers_agree(self, a: float, b: float, unit: str | None) -> bool:
        tolerance = self.tolerance(unit)
        limit = max(tolerance.absolute, tolerance.relative * max(abs(a), abs(b)))
        return abs(a - b) <= limit + 1e-9


def _dimension_order(text: str) -> list[str] | None:
    lowered = fold(text)
    mapping = {"Ш": "width", "W": "width", "B": "height", "H": "height", "Г": "depth", "D": "depth"}
    m = re.search(r"([ШWBHГD])\s*[XХ×*]\s*([ШWBHГD])\s*[XХ×*]\s*([ШWBHГD])", lowered)
    if not m:
        return None
    order = [mapping[c] for c in m.groups()]
    return order if len(set(order)) == 3 else None


def strip_markup(text: str) -> str:
    text = _BREAK_RE.sub("; ", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    return " ".join(text.split()).strip(" ;")


def normalize_label(label: str) -> str:
    return " ".join(_QUOTE_RE.sub("'", label.lower()).split()).strip(" :")


def raw_key(label: str) -> str:
    return "raw:" + re.sub(r"[^0-9a-zа-яіїєґ]+", "_", normalize_label(label)).strip("_")[:100]


def parse_number(text: str) -> float | None:
    m = _NUMBER_RE.search(text)
    if not m:
        return None
    integer = re.sub(r"[   ]", "", m.group(1))
    fraction = m.group(2)
    return float(f"{integer}.{fraction}") if fraction else float(integer)


def _format_number(value: float) -> str:
    return str(int(value)) if value == int(value) else f"{value:g}"


def _text(value: str) -> str:
    lowered = value.strip().lower()
    if lowered in _YES:
        return "yes"
    if lowered in _NO:
        return "no"
    return value.strip()


def normalize_enum(key: str, value: str) -> str:
    text = _text(value)
    if text in ("yes", "no"):
        return text
    if key == "energy_class":
        folded = fold(text).replace(" ", "")
        m = re.search(r"\b([A-G]\+{0,3})(?![A-Z])", folded)
        return m.group(1) if m else folded
    if key == "no_frost":
        lowered = text.lower()
        if re.search(r"no ?frost|ноу ?фрост|total no frost|full no frost", lowered):
            return "no_frost"
        if re.search(r"крапельн|капельн", lowered):
            return "drip"
        if re.search(r"ручн", lowered):
            return "manual"
    return text


@lru_cache
def load_attribute_catalog(path: Path) -> AttributeCatalog:
    return AttributeCatalog(yaml.safe_load(path.read_text("utf-8")))


def get_attribute_catalog() -> AttributeCatalog:
    return load_attribute_catalog(get_settings().data_dir / "attributes.yaml")
