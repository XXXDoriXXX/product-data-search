import pytest

from picklens.domain import Intent
from picklens.query.parser import parse_query


@pytest.mark.parametrize(
    ("text", "brand", "core", "suffix", "intent"),
    [
        ("характеристики Samsung RB38T600FSA/UA", "Samsung", "RB38T600FSA", "UA", Intent.SPECS),
        ("де є в наявності Bosch SMS4HVI33E і за якою ціною", "Bosch", "SMS4HVI33E", None, Intent.OFFERS),
        ("відгуки на Electrolux EW6SN406WI", "Electrolux", "EW6SN406WI", None, Intent.REVIEWS),
        ("скільки коштує б/у LG F2J3WS2W на OLX", "LG", "F2J3WS2W", None, Intent.USED),
        ("пральна машина Whirlpool FFB 7038 BV UA", "Whirlpool", "FFB7038BV", "UA", Intent.ALL),
        ("Indesit IWSC 6105 (CIS) ціна Київ", "Indesit", "IWSC6105", "CIS", Intent.OFFERS),
        ("Indesit OMTWSE 61051 WK UA", "Indesit", "OMTWSE61051WK", "UA", Intent.ALL),
        ("ціна Whirlpool FFB 8248 BV UA", "Whirlpool", "FFB8248BV", "UA", Intent.OFFERS),
        ("холодильник самсунг RB38T600FSA", "Samsung", "RB38T600FSA", None, Intent.ALL),
        ("LG GA-B509SQKL характеристики", "LG", "GAB509SQKL", None, Intent.SPECS),
    ],
)
def test_parse_query_extracts_brand_model_and_intent(
    text: str, brand: str, core: str, suffix: str | None, intent: Intent
) -> None:
    parsed = parse_query(text)
    assert parsed.brand == brand
    assert parsed.model is not None
    assert (parsed.model.core, parsed.model.suffix) == (core, suffix)
    assert parsed.intent == intent


def test_parse_query_detects_city_and_in_stock() -> None:
    parsed = parse_query("Bosch SMS4HVI33E в наявності у Львові")
    assert parsed.city == "Львів"
    assert parsed.in_stock


def test_parse_query_without_model_returns_none() -> None:
    parsed = parse_query("найкращий холодильник Samsung")
    assert parsed.brand == "Samsung"
    assert parsed.model is None


def test_parse_query_without_brand_still_finds_model() -> None:
    parsed = parse_query("характеристики EW6SN406WI")
    assert parsed.brand is None
    assert parsed.model is not None
    assert parsed.model.core == "EW6SN406WI"
