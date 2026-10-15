from typing import Any

import pytest

from picklens.domain import Verdict
from picklens.identity.matcher import CandidateEvidence, confirm_with_gtins, decide_identity
from picklens.identity.normalizer import normalize_model

SAMSUNG = normalize_model("RB38T600FSA/UA", "Samsung")
SAMSUNG_BARE = normalize_model("RB38T600FSA", "Samsung")
EAN = "08806090962172"


def page(**kwargs: Any) -> CandidateEvidence:
    return CandidateEvidence(url="https://shop.example/p1", **kwargs)


def test_gtin_match_wins_even_without_model_on_page() -> None:
    decision = decide_identity(SAMSUNG, page(gtins=["8806090962172"], title="Холодильник"), {EAN})
    assert decision.verdict == Verdict.SAME
    assert decision.rule == "gtin_match"
    assert decision.offers_allowed


def test_gtin_with_bad_check_digit_is_ignored() -> None:
    decision = decide_identity(SAMSUNG, page(gtins=["8806090962175"], title="Холодильник"), {EAN})
    assert decision.verdict == Verdict.DIFFERENT


def test_full_mpn_match_is_same() -> None:
    decision = decide_identity(SAMSUNG, page(structured_models=["RB38T600FSA/UA"], title="Samsung"))
    assert decision.verdict == Verdict.SAME
    assert decision.rule == "mpn_match"


def test_mpn_match_from_title_is_same() -> None:
    decision = decide_identity(SAMSUNG, page(title="Холодильник Samsung RB38T600FSA/UA"))
    assert decision.verdict == Verdict.SAME


def test_cyrillic_lookalikes_and_spacing_on_page_still_match() -> None:
    decision = decide_identity(SAMSUNG, page(title="Холодильник Samsung RВ38 Т600 FSА/UA"))
    assert decision.verdict == Verdict.SAME


def test_missing_market_suffix_on_ua_shop_is_variant_with_prices() -> None:
    decision = decide_identity(SAMSUNG, page(title="Холодильник Samsung RB38T600FSA"))
    assert decision.verdict == Verdict.SAME_VARIANT
    assert decision.offers_allowed


def test_bare_query_accepts_local_market_suffix_with_prices() -> None:
    decision = decide_identity(SAMSUNG_BARE, page(structured_models=["RB38T600FSA/UA"]))
    assert decision.verdict == Verdict.SAME_VARIANT
    assert decision.offers_allowed


def test_foreign_market_suffix_is_variant_without_prices() -> None:
    decision = decide_identity(SAMSUNG, page(structured_models=["RB38T600FSA/EF"]))
    assert decision.verdict == Verdict.SAME_VARIANT
    assert not decision.offers_allowed


def test_unknown_suffix_goes_to_judgment() -> None:
    decision = decide_identity(SAMSUNG, page(structured_models=["RB38T600FSA/ZZ9"]))
    assert decision.verdict == Verdict.NEEDS_JUDGMENT
    assert decision.rule == "unknown_suffix"


@pytest.mark.parametrize(
    ("query", "brand", "title"),
    [
        ("RB38T600FSA/UA", "Samsung", "Холодильник Samsung RB38T603FSA/UA"),
        ("RB38T600FSA/UA", "Samsung", "Холодильник Samsung RB38T600FWW/UA"),
        ("RB38T600FSA/UA", "Samsung", "Холодильник Samsung RB38T6000FSA"),
        ("SMS4HVI33E", "Bosch", "Посудомийна машина Bosch SMS4HVI35E"),
        ("SMS4HVI33E", "Bosch", "Посудомийна машина Bosch SMS4HVI33EX"),
        ("EW6SN406WI", "Electrolux", "Пральна машина Electrolux EW6SN426WI"),
        ("EW6SN406WI", "Electrolux", "Пральна машина Electrolux EW6SN406W"),
        ("F2J3WS2W", "LG", "Пральна машина LG F2J3WS2S"),
        ("F2J3WS2W", "LG", "Пральна машина LG F2J3NS2W"),
        ("FFB 7038 BV UA", "Whirlpool", "Пральна машина Whirlpool FFB 7038 WV UA"),
    ],
)
def test_neighbouring_models_are_different(query: str, brand: str, title: str) -> None:
    decision = decide_identity(normalize_model(query, brand), page(title=title))
    assert decision.verdict == Verdict.DIFFERENT
    assert decision.candidate_model is not None


def test_structured_field_for_other_model_beats_body_mention() -> None:
    decision = decide_identity(
        SAMSUNG,
        page(
            structured_models=["RB38T603FSA/UA"],
            title="Холодильник Samsung",
            page_text="Схожі товари: Samsung RB38T600FSA/UA",
        ),
    )
    assert decision.verdict == Verdict.DIFFERENT
    assert decision.rule == "core_mismatch"


def test_title_for_other_model_beats_body_mention() -> None:
    decision = decide_identity(
        SAMSUNG,
        page(title="Холодильник Samsung RB38T603FSA/UA", page_text="Порівняти з RB38T600FSA/UA"),
    )
    assert decision.verdict == Verdict.DIFFERENT


def test_structured_and_title_conflict_goes_to_judgment() -> None:
    decision = decide_identity(
        SAMSUNG,
        page(structured_models=["RB38T603FSA"], title="Холодильник Samsung RB38T600FSA/UA"),
    )
    assert decision.verdict == Verdict.NEEDS_JUDGMENT
    assert decision.rule == "structured_title_conflict"


def test_matching_model_with_conflicting_gtin_goes_to_judgment() -> None:
    decision = decide_identity(
        SAMSUNG,
        page(structured_models=["RB38T600FSA/UA"], gtins=["4242005270019"]),
        {EAN},
    )
    assert decision.verdict == Verdict.NEEDS_JUDGMENT
    assert decision.rule == "gtin_conflict"


def test_brand_conflict_goes_to_judgment_when_the_page_also_names_the_requested_brand() -> None:
    decision = decide_identity(SAMSUNG, page(brand="LG", title="Ущільнювач LG для Samsung RB38T600FSA/UA"))
    assert decision.verdict == Verdict.NEEDS_JUDGMENT
    assert decision.rule == "brand_conflict"


def test_other_brand_with_the_same_code_is_a_different_product() -> None:
    decision = decide_identity(SAMSUNG, page(brand="LG", title="LG RB38T600FSA/UA"))
    assert decision.verdict == Verdict.DIFFERENT
    assert decision.rule == "brand_mismatch"


GT_RACER = normalize_model("B-710", "GT Racer")


def test_unknown_brands_are_compared_by_name() -> None:
    headphones = page(brand="Defender", title="Навушники DEFENDER OutFit B710 Bluetooth чорно-синя")
    assert decide_identity(GT_RACER, headphones).verdict == Verdict.DIFFERENT
    chair = page(brand="GT Racer", title="Офісне крісло GT Racer B-710 Black")
    assert decide_identity(GT_RACER, chair).verdict == Verdict.SAME


def test_unknown_brand_missing_from_the_page_is_a_different_product() -> None:
    toner = page(title="Тонер OKI B710/720/730, 370г")
    decision = decide_identity(GT_RACER, toner)
    assert decision.verdict == Verdict.DIFFERENT
    assert decision.rule == "brand_not_on_page"
    in_body = page(title="Крісло B-710 чорне", page_text="Виробник: GT Racer. Крісло B-710 чорне")
    assert decide_identity(GT_RACER, in_body).verdict == Verdict.SAME
    spaced = page(title="Крісло офісне GTRacer B-710 чорне")
    assert decide_identity(GT_RACER, spaced).verdict == Verdict.SAME


def test_brand_alias_is_not_a_conflict() -> None:
    decision = decide_identity(SAMSUNG, page(brand="САМСУНГ", title="RB38T600FSA/UA"))
    assert decision.verdict == Verdict.SAME


def test_model_only_in_search_snippet_is_rejected() -> None:
    decision = decide_identity(
        SAMSUNG, page(title="Холодильники Samsung — каталог", page_text="Ціни від 20 000")
    )
    assert decision.verdict == Verdict.DIFFERENT
    assert decision.rule == "model_not_on_page"


def test_model_in_breadcrumbs_counts() -> None:
    decision = decide_identity(
        SAMSUNG, page(title="Товар 123", breadcrumbs=["Холодильники", "RB38T600FSA/UA"])
    )
    assert decision.verdict == Verdict.SAME


def test_bosch_production_index_is_variant_with_prices() -> None:
    decision = decide_identity(normalize_model("SMS4HVI33E", "Bosch"), page(title="Bosch SMS4HVI33E/01"))
    assert decision.verdict == Verdict.SAME_VARIANT
    assert decision.offers_allowed


def test_whirlpool_spaced_and_glued_forms_match() -> None:
    query = normalize_model("FFB 7038 BV UA", "Whirlpool")
    assert decide_identity(query, page(title="Whirlpool FFB7038BVUA")).verdict == Verdict.SAME
    assert decide_identity(query, page(title="Whirlpool FFB 7038 BV")).verdict == Verdict.SAME_VARIANT


def test_lg_internal_sku_with_market_is_variant() -> None:
    decision = decide_identity(
        normalize_model("F2J3WS2W", "LG"), page(structured_models=["F2J3WS2W.ABWEEUR"])
    )
    assert decision.verdict == Verdict.SAME_VARIANT
    assert not decision.offers_allowed


def test_generic_shop_sku_does_not_block_title_match() -> None:
    decision = decide_identity(SAMSUNG, page(structured_models=["123456"], title="Samsung RB38T600FSA/UA"))
    assert decision.verdict == Verdict.SAME


def test_comparison_page_naming_two_models_goes_to_judgment() -> None:
    decision = decide_identity(SAMSUNG, page(title="Порівняння RB38T600FSA vs RB38T603FSA"))
    assert decision.verdict == Verdict.NEEDS_JUDGMENT
    assert decision.rule == "multiple_models_in_title"


def test_structured_match_outweighs_sibling_in_title() -> None:
    decision = decide_identity(
        SAMSUNG,
        page(structured_models=["RB38T600FSA/UA"], title="Samsung RB38T600FSA/UA (аналог RB38T603FSA)"),
    )
    assert decision.verdict == Verdict.SAME


def test_listing_page_mentioning_model_only_in_body_goes_to_judgment() -> None:
    decision = decide_identity(
        SAMSUNG,
        page(
            title="Холодильники",
            breadcrumbs=["Великопобутова техніка", "Холодильники"],
            page_text="ТОП-5 Холодильник Samsung RB38T600FSA/UA Холодильник Beko B5BC",
        ),
    )
    assert decision.verdict == Verdict.NEEDS_JUDGMENT
    assert decision.rule == "body_only_mention"


def test_a_requested_barcode_confirms_a_page_that_names_the_model() -> None:
    tefal = normalize_model("HB943838", "Tefal")
    hotline = page(
        brand="Tefal",
        title="Tefal Infiny Force V2 3in1 HB943 (HB943838)",
        structured_models=["Infiny Force V2 3in1 HB943"],
        gtins=["3016661158339"],
    )
    undecided = decide_identity(tefal, hotline)
    assert undecided.verdict == Verdict.NEEDS_JUDGMENT
    confirmed = confirm_with_gtins(undecided, hotline.gtins, {"3016661158339"})
    assert confirmed.verdict == Verdict.SAME
    assert confirmed.rule == "requested_gtin_match"
    assert confirmed.offers_allowed
    assert confirm_with_gtins(undecided, hotline.gtins, {"4006381333931"}) is undecided


def test_a_requested_barcode_never_admits_a_page_without_the_model() -> None:
    tefal = normalize_model("HB943838", "Tefal")
    other = page(brand="Tefal", title="Tefal Easy Fry XXL", gtins=["3016661158339"])
    rejected = decide_identity(tefal, other)
    assert rejected.verdict == Verdict.DIFFERENT
    assert confirm_with_gtins(rejected, other.gtins, {"3016661158339"}) is rejected
