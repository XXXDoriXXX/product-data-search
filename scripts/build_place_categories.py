import json
from pathlib import Path
from typing import Any

import httpx

SCHEMA_URL = "https://cdn.jsdelivr.net/npm/@openstreetmap/id-tagging-schema@7.4.0/dist"
LANGUAGES = ("uk", "ru", "pl", "en", "de", "cs", "sk", "ro")
PLACE_KEYS = frozenset({"amenity", "shop", "tourism", "leisure", "craft", "healthcare", "office"})
NOT_A_PLACE = ("vending_machine", "parking", "bicycle_parking", "bench", "waste", "recycling", "baking_oven")
TARGET = Path(__file__).resolve().parents[1] / "data" / "place_categories.json"


def words(value: Any) -> list[str]:
    listed = value if isinstance(value, list) else str(value or "").replace("\n", ",").split(",")
    return [word.strip().lower() for word in listed if word.strip()]


def is_place(preset_id: str, preset: dict[str, Any]) -> bool:
    kind, _, rest = preset_id.partition("/")
    return (
        kind in PLACE_KEYS
        and bool(rest)
        and not rest.startswith(NOT_A_PLACE)
        and preset.get("searchable") is not False
        and "*" not in preset["tags"].values()
        and "point" in preset["geometry"]
    )


def main() -> None:
    presets = httpx.get(f"{SCHEMA_URL}/presets.min.json").raise_for_status().json()
    categories: dict[str, dict[str, Any]] = {
        preset_id: {"tags": preset["tags"], "names": {}, "terms": {}}
        for preset_id, preset in presets.items()
        if is_place(preset_id, preset)
    }
    for language in LANGUAGES:
        translated = httpx.get(f"{SCHEMA_URL}/translations/{language}.min.json").raise_for_status().json()
        for preset_id, text in translated[language]["presets"]["presets"].items():
            if preset_id not in categories or not text.get("name"):
                continue
            categories[preset_id]["names"][language] = text["name"]
            terms = [*words(text.get("aliases")), *words(text.get("terms"))]
            if terms:
                categories[preset_id]["terms"][language] = list(dict.fromkeys(terms))
    TARGET.write_text(json.dumps(categories, ensure_ascii=False, sort_keys=True, indent=0) + "\n", "utf-8")


if __name__ == "__main__":
    main()
