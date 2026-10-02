from datetime import UTC, datetime
from pathlib import Path

from picklens.domain import FetchRequest, SearchHit
from picklens.eval.build import sibling_cores, slug_text
from picklens.eval.golden import GoldenModel, GoldenSpec, LabeledPage, load_golden, save_golden
from picklens.eval.recording import FetchStats, RecordingFetchClient, ReplayFetchClient
from picklens.eval.runner import (
    ModelResult,
    PairOutcome,
    compare_specs,
    index_patterns,
    latest_cassette,
    render_report,
    url_index_snapshot_path,
)
from picklens.extract.attributes import get_attribute_catalog
from picklens.identity.normalizer import normalize_model
from picklens.mocks import FixtureFetchClient
from picklens.registry import get_domain_registry
from picklens.service.schemas import Freshness, ProductAnswer, ProductQuery, SourceRef, SpecOut

MODEL = normalize_model("RB38T600FSA/UA", "Samsung")


def test_sibling_cores_skip_truncated_and_extended_codes() -> None:
    bosch = normalize_model("WAN28263UA", "Bosch")
    hits = [
        SearchHit(url="https://a.ua/1", title="Bosch WAN28263 пральна", provider="t"),
        SearchHit(url="https://a.ua/2", title="Bosch WAN28263UA11", provider="t"),
        SearchHit(url="https://a.ua/3", title="Bosch WAN28264UA", provider="t"),
    ]
    counts, _ = sibling_cores(bosch, hits)
    assert set(counts) == {"WAN28264UA"}


def test_sibling_cores_reads_titles_and_slugs() -> None:
    hits = [
        SearchHit(
            url="https://ek.ua/x",
            title=slug_text("https://ek.ua/ua/cmp/1/rb38t600fsa-vs-rb38t603fsa/"),
            provider="t",
        ),
        SearchHit(url="https://shop.ua/y", title="Холодильник Samsung RB38T600FWW/UA", provider="t"),
        SearchHit(url="https://shop.ua/z", title="Пральна машина Samsung WW80T4020EE", provider="t"),
    ]
    counts, evidence = sibling_cores(MODEL, hits)
    assert set(counts) == {"RB38T603FSA", "RB38T600FWW"}
    assert evidence["RB38T603FSA"].url == "https://ek.ua/x"


def spec(key: str, value: str, num: float | None, unit: str | None) -> SpecOut:
    return SpecOut(
        key=key,
        label=key,
        value=value,
        value_num=num,
        unit=unit,
        confidence=0.95,
        status="resolved",
        sources=[SourceRef(url="https://samsung.com/ua/x", domain="samsung.com")],
    )


def answer(*specs: SpecOut) -> ProductAnswer:
    return ProductAnswer(
        query=ProductQuery(brand="Samsung", model="RB38T600FSA/UA"),
        product=None,
        confidence=0.9,
        specs=list(specs),
        sources=[SourceRef(url="https://samsung.com/ua/x", domain="samsung.com")],
        freshness=Freshness(served_from_cache=False),
        total_cost_usd=0.0,
        trace_id="t",
    )


def golden() -> GoldenModel:
    return GoldenModel(
        brand="Samsung",
        model="RB38T600FSA/UA",
        specs={
            "height": GoldenSpec(label="Висота", value="203", value_num=203, unit="cm"),
            "energy_class": GoldenSpec(label="Клас", value="E"),
            "noise_level": GoldenSpec(label="Шум", value="35", value_num=35, unit="dB"),
        },
        labeled_pages=[LabeledPage(url="https://shop.ua/p", label_model="RB38T600FSA/UA")],
    )


def test_compare_specs_uses_tolerance_and_reports_mismatches() -> None:
    compared, correct, mismatches = compare_specs(
        golden(),
        answer(
            spec("height", "203.4", 203.4, "cm"),
            spec("energy_class", "e", None, None),
            spec("noise_level", "37", 37, "dB"),
        ),
        get_attribute_catalog(),
    )
    assert (compared, correct) == (3, 2)
    assert mismatches == ["noise_level: golden 35 vs answer 37"]


def test_golden_round_trip(tmp_path: Path) -> None:
    save_golden(tmp_path, golden())
    loaded = load_golden(tmp_path)
    assert loaded[0].specs["height"].value_num == 203
    assert loaded[0].needs_review


async def test_cassette_records_and_replays(tmp_path: Path) -> None:
    cassette = tmp_path / "run.jsonl.gz"
    registry = get_domain_registry()
    live_stats = FetchStats(registry)
    recorder = RecordingFetchClient(
        FixtureFetchClient({"https://comfy.ua/p": "<html>ok</html>"}), cassette, live_stats
    )
    first = await recorder.fetch(FetchRequest(url="https://comfy.ua/p"))
    await recorder.fetch(FetchRequest(url="https://comfy.ua/missing"))
    await recorder.close()
    replay_stats = FetchStats(registry)
    replay = ReplayFetchClient(cassette, replay_stats)
    again = await replay.fetch(FetchRequest(url="https://comfy.ua/p"))
    unknown = await replay.fetch(FetchRequest(url="https://comfy.ua/never"))
    assert again.body == first.body
    assert unknown.error == "not_in_cassette"
    assert live_stats.rates()["comfy.ua"] == (2, 2)


def test_report_contains_every_metric() -> None:
    result = ModelResult(golden(), answer(spec("height", "203", 203, "cm")), 12.5, 0.0)
    result.compared, result.correct = 1, 1
    result.pairs = [
        PairOutcome("RB38T600FSA/UA", "https://a", "RB38T600FSA/UA", True, "same", "mpn_match"),
        PairOutcome("RB38T600FSA/UA", "https://b", "RB38T603FSA", False, "different", "model_not_on_page"),
        PairOutcome(
            "RB38T600FSA/UA", "https://c", "RB38T600FSA/UA", True, "needs_judgment", "unknown_suffix"
        ),
    ]
    stats = FetchStats(get_domain_registry())
    report = render_report([result], stats, "replay", get_domain_registry(), ["note"])
    for needle in (
        "Precision",
        "Recall",
        "кроку 5",
        "чужої моделі",
        "критичних атрибутів",
        "Покриття",
        "фетчу",
        "p50",
        "вартість",
    ):
        assert needle in report
    assert "100.0% (TP 1, FP 0)" in report
    assert "50.0% (TP 1, FN 1)" in report
    assert datetime.now(UTC).date().isoformat() in report


def test_url_index_snapshot_sits_next_to_cassette_and_covers_neighbours() -> None:
    cassette = Path("data/eval/cassettes/2026-09-28T0100.jsonl.gz")
    assert url_index_snapshot_path(cassette).name == "2026-09-28T0100.url_index.jsonl.gz"
    assert index_patterns([golden()]) == ["%RB38T600%"]
    assert latest_cassette(Path("does-not-exist")) is None
