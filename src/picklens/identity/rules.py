import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from picklens.config import get_settings


@dataclass(frozen=True)
class BrandRules:
    brand: str
    suffix_separators: tuple[str, ...] = ("/",)
    market_suffixes: frozenset[str] = frozenset()
    color_suffixes: frozenset[str] = frozenset()
    glued_tails: tuple[str, ...] = ()
    production_index: re.Pattern[str] | None = None

    def suffix_kind(self, suffix: str | None) -> str:
        if not suffix:
            return "none"
        if suffix in self.market_suffixes:
            return "market"
        if suffix in self.color_suffixes:
            return "color"
        if self.production_index is not None and self.production_index.fullmatch(suffix):
            return "revision"
        return "unknown"


@dataclass
class BrandCatalog:
    canonical_by_alias: dict[str, str]
    rules_by_brand: dict[str, BrandRules]
    default_rules: BrandRules
    aliases_by_brand: dict[str, list[str]] = field(default_factory=dict)

    def canonical(self, brand: str | None) -> str | None:
        if not brand:
            return None
        return self.canonical_by_alias.get(_alias_key(brand))

    def rules_for(self, brand: str | None) -> BrandRules:
        canonical = self.canonical(brand) if brand else None
        if canonical is None:
            return self.default_rules
        return self.rules_by_brand.get(canonical, self.default_rules)

    def brand_key(self, brand: str) -> str:
        return self.canonical(brand) or _alias_key(brand)

    def mentioned(self, brand: str, texts: list[str]) -> bool:
        haystack = " ".join(_alias_key(text) for text in texts if text)
        keys = {_alias_key(alias) for alias in [brand, *self.aliases(self.canonical(brand) or brand)]}
        return any(key and key in haystack for key in keys)

    def aliases(self, brand: str) -> list[str]:
        return self.aliases_by_brand.get(brand, [brand.lower()])


def _alias_key(value: str) -> str:
    return re.sub(r"[\s\-_'’`]+", "", value.strip().lower())


def _load_rules(raw: dict[str, Any]) -> BrandRules:
    production_index = raw.get("production_index")
    return BrandRules(
        brand=raw["brand"],
        suffix_separators=tuple(raw.get("suffix_separators") or ["/"]),
        market_suffixes=frozenset(s.upper() for s in raw.get("market_suffixes") or []),
        color_suffixes=frozenset(s.upper() for s in raw.get("color_suffixes") or []),
        glued_tails=tuple(sorted((s.upper() for s in raw.get("glued_tails") or []), key=len, reverse=True)),
        production_index=re.compile(production_index) if production_index else None,
    )


def load_brand_catalog(data_dir: Path) -> BrandCatalog:
    brands_raw: dict[str, list[str]] = yaml.safe_load((data_dir / "brands.yaml").read_text("utf-8"))["brands"]
    canonical_by_alias: dict[str, str] = {}
    aliases_by_brand: dict[str, list[str]] = {}
    for canonical, aliases in brands_raw.items():
        names = [canonical, *(aliases or [])]
        aliases_by_brand[canonical] = sorted({n.lower() for n in names}, key=len, reverse=True)
        for name in names:
            canonical_by_alias[_alias_key(name)] = canonical

    rules_by_brand: dict[str, BrandRules] = {}
    default_rules = BrandRules(brand="default")
    for path in sorted((data_dir / "brand_rules").glob("*.yaml")):
        rules = _load_rules(yaml.safe_load(path.read_text("utf-8")))
        if rules.brand == "default":
            default_rules = rules
        else:
            rules_by_brand[canonical_by_alias.get(_alias_key(rules.brand), rules.brand)] = rules
    return BrandCatalog(canonical_by_alias, rules_by_brand, default_rules, aliases_by_brand)


@lru_cache
def get_brand_catalog() -> BrandCatalog:
    return load_brand_catalog(get_settings().data_dir)
