import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from pds.config import get_settings
from pds.places.words import has_words, words

IN_BRACKETS_RE = re.compile(r"\s*\([^)]*\)")
SEVERAL_VALUES_RE = re.compile(r"[;_\s]+")


class Category(BaseModel):
    id: str
    tags: dict[str, str]
    names: dict[str, str]
    terms: dict[str, list[str]]

    @property
    def parent(self) -> str:
        return "/".join(self.id.split("/")[:2])

    def name(self, language: str) -> str:
        return self.names.get(language) or self.names.get("en") or self.id.split("/")[-1]

    def all_names(self) -> list[str]:
        return [IN_BRACKETS_RE.sub("", name) for name in self.names.values()]

    def all_terms(self) -> list[str]:
        return [term for terms in self.terms.values() for term in terms]

    def describes(self, tags: dict[str, str]) -> bool:
        wanted = {"cuisine": self.tags["cuisine"]} if "cuisine" in self.tags else self.tags
        return all(
            tags.get(key) == value or value in SEVERAL_VALUES_RE.split(tags.get(key, ""))
            for key, value in wanted.items()
        )


class CategoryCatalog:
    def __init__(self, categories: list[Category], groups: list[list[str]]) -> None:
        self._by_id = {category.id: category for category in categories}
        self._groups = groups
        self._names = [(c, [words(name) for name in c.all_names()]) for c in categories]
        self._terms = [(c, [words(term) for term in c.all_terms()]) for c in categories]
        self._by_tag: defaultdict[tuple[str, str], list[Category]] = defaultdict(list)
        for category in categories:
            self._by_tag[next(iter(category.tags.items()))].append(category)

    @classmethod
    def load(cls, directory: Path) -> "CategoryCatalog":
        raw: dict[str, Any] = json.loads((directory / "place_categories.json").read_text("utf-8"))
        settings: dict[str, Any] = yaml.safe_load((directory / "place_groups.yaml").read_text("utf-8"))
        raw.update(settings["extra_categories"])
        for category_id, terms in settings["extra_terms"].items():
            raw[category_id]["terms"]["extra"] = terms
        return cls([Category(id=key, **value) for key, value in raw.items()], settings["groups"])

    def by_id(self, category_id: str) -> Category:
        return self._by_id[category_id]

    def matching(self, query: str) -> list[Category]:
        asked = words(query)
        exact = [c for c, names in self._names if asked in names]
        by_term = [c for c, terms in self._terms if asked in terms]
        if exact:
            return exact + [c for c in by_term if c not in exact and c.parent == exact[0].parent]
        return by_term or [c for c, names in self._names if any(has_words(name, asked) for name in names)]

    def related(self, matched: list[Category]) -> list[Category]:
        parents = {category.parent for category in matched}
        return [
            self._by_id[category_id]
            for group in self._groups
            if parents & set(group)
            for category_id in group
        ]

    def generic_words(self, query: str) -> frozenset[str]:
        matched = self.matching(query)
        names = [name for c in [*matched, *self.related(matched)] for name in c.all_names()]
        return frozenset(word for text in [query, *names] for word in words(text))

    def of(self, tags: dict[str, str]) -> Category | None:
        fitting = [
            c for tag in tags.items() for c in self._by_tag.get(tag, []) if c.tags.items() <= tags.items()
        ]
        return max(fitting, key=lambda c: len(c.tags), default=None)


@lru_cache
def get_category_catalog() -> CategoryCatalog:
    return CategoryCatalog.load(get_settings().data_dir)
