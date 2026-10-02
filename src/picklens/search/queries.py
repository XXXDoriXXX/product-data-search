from picklens.domain import Intent
from picklens.identity.normalizer import ModelId, compact

INTENT_WORDS: dict[Intent, list[str]] = {
    Intent.SPECS: ["характеристики"],
    Intent.OFFERS: ["ціна купити"],
    Intent.REVIEWS: ["відгуки"],
    Intent.USED: ["б/у olx"],
    Intent.ALL: ["характеристики ціна"],
}


def display_model(model: ModelId) -> str:
    return model.raw.strip() or model.full


def build_queries(model: ModelId, intent: Intent, max_queries: int = 4) -> list[str]:
    brand = model.brand or ""
    shown = display_model(model)
    queries: list[str] = []

    def add(query: str) -> None:
        query = " ".join(query.split())
        if query and query not in queries:
            queries.append(query)

    head = shown.split("/", 1)[0].strip()
    phrase = head if compact(head) == model.core else model.core
    add(f'{brand} "{phrase}"')
    for word in INTENT_WORDS.get(intent, []):
        add(f"{brand} {shown} {word}")
    if shown.replace(" ", "") != model.core:
        add(f"{brand} {shown}")
    add(f"{model.core} {brand}".strip())
    return queries[:max_queries]


def site_query(model: ModelId, domain: str) -> str:
    return f"site:{domain} {model.core}"
