from datetime import UTC, datetime, timedelta

from picklens.extract.attributes import get_attribute_catalog
from picklens.resolve.truth import Fact, TruthParams, resolve_attributes

NOW = datetime(2026, 9, 27, tzinfo=UTC)
CATALOG = get_attribute_catalog()


def fact(domain: str, value: float, copy_group: str | None = None, key: str = "volume_total") -> Fact:
    return Fact(
        key=key,
        label="Загальний об'єм",
        value_text=f"{value:g}",
        value_num=value,
        unit="l",
        domain=domain,
        source_url=f"https://{domain}/p",
        fetched_at=NOW - timedelta(hours=1),
        extractor="test",
        raw_snippet=f"Загальний об'єм: {value:g} л",
        copy_group=copy_group,
    )


PRIORS = {
    "samsung.com": 0.95,
    "rozetka.com.ua": 0.7,
    "comfy.ua": 0.7,
    "foxtrot.com.ua": 0.7,
    "shop-a.ua": 0.5,
    "shop-b.ua": 0.5,
    "shop-c.ua": 0.5,
    "feed.ua": 0.85,
}


def resolve(*facts: Fact) -> tuple[str, float, str, list[str]]:
    priors = {f.domain: PRIORS[f.domain] for f in facts}
    resolutions, _ = resolve_attributes({"volume_total": list(facts)}, priors, CATALOG, TruthParams())
    r = resolutions[0]
    return r.value_text, r.confidence, r.status, r.reasons


def test_manufacturer_alone_is_resolved() -> None:
    value, confidence, status, _ = resolve(fact("samsung.com", 385))
    assert (value, status) == ("385", "resolved")
    assert confidence > 0.9


def test_single_retailer_is_disputed_for_low_confidence() -> None:
    _, confidence, status, reasons = resolve(fact("rozetka.com.ua", 390))
    assert status == "disputed"
    assert confidence < 0.8
    assert "confidence" in reasons[0]


def test_two_agreeing_retailers_are_resolved() -> None:
    value, confidence, status, _ = resolve(fact("rozetka.com.ua", 390), fact("comfy.ua", 390.4))
    assert value == "390"
    assert status == "resolved"
    assert confidence > 0.85


def test_manufacturer_beats_single_disagreeing_retailer() -> None:
    value, _, status, _ = resolve(fact("samsung.com", 385), fact("rozetka.com.ua", 390))
    assert value == "385"
    assert status == "resolved"


def test_copied_descriptions_do_not_multiply_weight() -> None:
    copies = [fact(d, 400, copy_group="same-feed") for d in ("shop-a.ua", "shop-b.ua", "shop-c.ua")]
    value, _, _, _ = resolve(*copies, fact("rozetka.com.ua", 385), fact("comfy.ua", 385))
    assert value == "385"


def test_independent_small_shops_do_add_up() -> None:
    independent = [fact(d, 400) for d in ("shop-a.ua", "shop-b.ua", "shop-c.ua")]
    value, _, _, _ = resolve(*independent, fact("rozetka.com.ua", 385))
    assert value == "400"


def test_two_strong_sources_disagreeing_is_disputed() -> None:
    _, _, status, reasons = resolve(fact("samsung.com", 385), fact("feed.ua", 376))
    assert status == "disputed"
    assert any("strong sources disagree" in r for r in reasons)


def test_trust_is_learned_from_agreement() -> None:
    facts = {
        "volume_total": [fact("samsung.com", 385), fact("rozetka.com.ua", 385), fact("shop-a.ua", 400)],
        "height": [
            fact("samsung.com", 203, key="height"),
            fact("rozetka.com.ua", 203, key="height"),
            fact("shop-a.ua", 190, key="height"),
        ],
    }
    priors = {d: PRIORS[d] for d in ("samsung.com", "rozetka.com.ua", "shop-a.ua")}
    _, trust = resolve_attributes(facts, priors, CATALOG, TruthParams())
    assert trust["shop-a.ua"] < PRIORS["shop-a.ua"]
    assert trust["rozetka.com.ua"] > PRIORS["rozetka.com.ua"]


def test_manufacturer_outvoted_by_retailers_is_disputed() -> None:
    value, _, status, reasons = resolve(
        fact("samsung.com", 114),
        fact("rozetka.com.ua", 112),
        fact("comfy.ua", 112),
        fact("foxtrot.com.ua", 112),
    )
    assert value == "112"
    assert status == "disputed"
    assert any("outvoted" in r for r in reasons)
