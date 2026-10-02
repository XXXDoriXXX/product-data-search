import pytest

from picklens.identity.gtin import is_valid_gtin, normalize_gtin
from picklens.identity.normalizer import compact, find_model_in_text, fold, model_like_tokens, normalize_model


@pytest.mark.parametrize(
    ("raw", "brand", "core", "suffix"),
    [
        ("RB38T600FSA/UA", "Samsung", "RB38T600FSA", "UA"),
        ("rb38t600fsa/ua", "samsung", "RB38T600FSA", "UA"),
        ("RB 38 T600 FSA / UA", "Samsung", "RB38T600FSA", "UA"),
        ("RB38T600FSA", "Samsung", "RB38T600FSA", None),
        ("RВ38Т600FSА/UA", "Samsung", "RB38T600FSA", "UA"),
        ("rв38т600fsа", "Samsung", "RB38T600FSA", None),
        ("рв38т600fsа", "Samsung", "PB38T600FSA", None),
        ("SMS-4HVI-33E", "Bosch", "SMS4HVI33E", None),
        ("SMS4HVI33E/01", "Bosch", "SMS4HVI33E", "01"),
        ("F2J3WS2W", "LG", "F2J3WS2W", None),
        ("F2J3WS2W.ABWEEUR", "LG", "F2J3WS2W", "ABWEEUR"),
        ("GA-B509SQKL", "LG", "GAB509SQKL", None),
        ("FFB 7038 BV UA", "Whirlpool", "FFB7038BV", "UA"),
        ("FFB7038BVUA", "Whirlpool", "FFB7038BV", "UA"),
        ("IWSC 6105 (CIS)", "Indesit", "IWSC6105", "CIS"),
        ("EW6SN406WI", "Electrolux", "EW6SN406WI", None),
        ("ew6sn406wi", None, "EW6SN406WI", None),
        ("WW80T4020EE/UA", "Самсунг", "WW80T4020EE", "UA"),
    ],
)
def test_normalize_model_splits_core_and_suffix(
    raw: str, brand: str | None, core: str, suffix: str | None
) -> None:
    model = normalize_model(raw, brand)
    assert (model.core, model.suffix) == (core, suffix)


def test_normalize_model_canonicalizes_brand_aliases() -> None:
    assert normalize_model("WW80T4020EE/UA", "самсунг").brand == "Samsung"
    assert normalize_model("F2J3WS2W", "lg").canonical_id == "lg:F2J3WS2W"


def test_glued_tail_is_not_split_for_brands_without_that_rule() -> None:
    assert normalize_model("SMS4HVI33EUA", "Bosch").core == "SMS4HVI33EUA"


def test_samsung_glued_market_tails_are_split() -> None:
    assert normalize_model("WW80FG5L32AELE", "Samsung").full == "WW80FG5L32AE/LE"
    assert normalize_model("RB50DG601EB1UA", "Samsung").full == "RB50DG601EB1/UA"


def test_glued_tail_never_leaves_a_too_short_core() -> None:
    assert normalize_model("ABUA", "Whirlpool").core == "ABUA"


def test_fold_maps_cyrillic_lookalikes_to_latin() -> None:
    assert fold("АВЕКМНОРСТХІ") == "ABEKMHOPCTXI"
    assert compact("а-в.е к_м") == "ABEKM"


@pytest.mark.parametrize(
    ("text", "expected_suffix"),
    [
        ("Холодильник Samsung RB38T600FSA/UA", "UA"),
        ("Холодильник Samsung RB38T600FSA", None),
        ("Samsung RB 38 T600 FSA/UA, 385 л", "UA"),
        ("Модель: rb38t600fsa (UA)", "UA"),
        ("Samsung RВ38Т600FSА", None),
    ],
)
def test_find_model_in_text_accepts_spacing_case_and_cyrillic(text: str, expected_suffix: str | None) -> None:
    model = normalize_model("RB38T600FSA/UA", "Samsung")
    matches = find_model_in_text(model, text)
    assert matches
    assert matches[0].suffix == expected_suffix


@pytest.mark.parametrize(
    "text",
    [
        "Холодильник Samsung RB38T603FSA/UA",
        "Samsung RB38T600FSAW",
        "Samsung XRB38T600FSA",
        "Samsung RB38T6000FSA",
        "Samsung RB38T600FS",
    ],
)
def test_find_model_in_text_rejects_neighbouring_models(text: str) -> None:
    model = normalize_model("RB38T600FSA", "Samsung")
    assert find_model_in_text(model, text) == []


def test_find_model_in_text_splits_glued_market_tail() -> None:
    model = normalize_model("FFB 7038 BV UA", "Whirlpool")
    matches = find_model_in_text(model, "Пральна машина Whirlpool FFB 7038 BV UA біла")
    assert [m.suffix for m in matches] == ["UA"]
    assert find_model_in_text(model, "Whirlpool FFB7038BVUA")[0].suffix == "UA"
    assert find_model_in_text(model, "Whirlpool FFB 7038 BVX") == []


def test_model_like_tokens_skip_units_and_plain_numbers() -> None:
    tokens = model_like_tokens("Пральна машина LG F2J3WS2W 6.5 кг 1200об/хв 220В 60см")
    assert tokens == ["F2J3WS2W"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("8806090962172", "08806090962172"),
        ("8806 0909 6217 2", "08806090962172"),
        ("4242005270019", "04242005270019"),
        ("8806090962175", None),
        ("123", None),
        ("0000000000000", None),
        (None, None),
    ],
)
def test_normalize_gtin_validates_check_digit(value: str | None, expected: str | None) -> None:
    assert normalize_gtin(value) == expected


def test_is_valid_gtin_supports_all_lengths() -> None:
    assert is_valid_gtin("96385074")
    assert is_valid_gtin("036000291452")
    assert is_valid_gtin("10036000291459")
    assert not is_valid_gtin("96385075")


def test_short_codes_match_only_when_the_brand_is_known() -> None:
    branded = normalize_model("B-30", "GT Racer")
    assert find_model_in_text(branded, "Крісло офісне GT Racer B-30 темно-сірий")
    assert not find_model_in_text(branded, "Крісло офісне GT Racer B-300")
    assert not find_model_in_text(normalize_model("B-30"), "Крісло B-30")
