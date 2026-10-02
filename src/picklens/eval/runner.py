import argparse
import asyncio
import gzip
import json
import re
import statistics
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import fakeredis
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from picklens.config import ROOT_DIR, Settings, get_settings
from picklens.db.models import UrlIndexEntry
from picklens.db.session import Database
from picklens.domain import ExtractedRecord, Intent, SourceType, Verdict
from picklens.eval.golden import GoldenModel, load_golden
from picklens.eval.recording import FetchStats, RecordingFetchClient, ReplayFetchClient
from picklens.extract.attributes import AttributeCatalog, get_attribute_catalog
from picklens.fetch.base import FetchClient
from picklens.fetch.factory import build_fetch_client
from picklens.identity.matcher import decide_identity
from picklens.identity.normalizer import ModelId, find_model_in_text, normalize_model
from picklens.observability import configure_logging, get_logger
from picklens.redis_client import connect
from picklens.registry import DomainRegistry, get_domain_registry
from picklens.search.sitemap_crawler import slug_of
from picklens.service.container import Container, build_container
from picklens.service.orchestrator import evidence_for
from picklens.service.schemas import ProductAnswer, ProductQuery
from picklens.sites.registry import get_adapter_registry

log = get_logger(__name__)
EVAL_DATABASE = "pds_eval"
EVAL_REDIS_DB = 14
STRONG = frozenset({SourceType.MANUFACTURER, SourceType.TOP_RETAILER})
TARGETS = {
    "precision": 0.99,
    "recall": 0.85,
    "foreign_share": 0.01,
    "attribute_accuracy": 0.95,
    "coverage": 1.0,
    "fetch_success_top": 0.90,
}


@dataclass
class PairOutcome:
    query_model: str
    url: str
    label_model: str
    positive: bool
    verdict: str
    rule: str


@dataclass
class ModelResult:
    golden: GoldenModel
    answer: ProductAnswer | None
    latency_s: float
    cost_usd: float
    pairs: list[PairOutcome] = field(default_factory=list)
    unfetched_pairs: int = 0
    foreign_urls: list[str] = field(default_factory=list)
    label_conflicts: list[str] = field(default_factory=list)
    compared: int = 0
    correct: int = 0
    mismatches: list[str] = field(default_factory=list)
    coverage_ok: bool = False
    error: str | None = None


def eval_database_url(base_url: str) -> str:
    return make_url(base_url).set(database=EVAL_DATABASE).render_as_string(hide_password=False)


async def prepare_database(base_url: str) -> str:
    admin = create_async_engine(base_url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        exists = (
            await conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": EVAL_DATABASE})
        ).scalar()
        if not exists:
            await conn.execute(text(f"CREATE DATABASE {EVAL_DATABASE}"))
    await admin.dispose()
    url = eval_database_url(base_url)
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()
    config = Config(str(ROOT_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT_DIR / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    await asyncio.to_thread(command.upgrade, config, "head")
    return url


def slug_names(model: ModelId, url: str) -> bool:
    return bool(find_model_in_text(model, re.sub(r"[/_\-+.]+", " ", slug_of(url))))


def compare_specs(
    golden: GoldenModel, answer: ProductAnswer, catalog: AttributeCatalog
) -> tuple[int, int, list[str]]:
    resolved = {s.key: s for s in answer.specs}
    compared = correct = 0
    mismatches: list[str] = []
    for key, expected in golden.specs.items():
        got = resolved.get(key)
        if got is None:
            continue
        compared += 1
        if expected.value_num is not None and got.value_num is not None:
            same = expected.unit == got.unit and catalog.numbers_agree(
                expected.value_num, got.value_num, got.unit
            )
        else:
            same = expected.value.casefold().strip() == got.value.casefold().strip()
        if same:
            correct += 1
        else:
            mismatches.append(f"{key}: golden {expected.value} vs answer {got.value}")
    return compared, correct, mismatches


async def page_view(container: Container, url: str) -> tuple[str, ExtractedRecord] | None:
    adapter = get_adapter_registry().for_url(url)
    fetched = await container.fetch.fetch(adapter.product_request(url))
    if not fetched.ok:
        return None
    record = await adapter.extract(url, fetched, container.fetch)
    if record is None:
        return None
    return " ".join([record.title or "", *record.breadcrumbs, *record.model_strings]), record


async def evaluate_pairs(
    container: Container, golden: GoldenModel, model: ModelId, result: ModelResult
) -> None:
    catalog = get_attribute_catalog()
    gtins = {golden.ean} if golden.ean else set()
    for page in golden.labeled_pages:
        label = normalize_model(page.label_model, golden.brand)
        view = await page_view(container, page.url)
        if view is None:
            result.unfetched_pairs += 1
            continue
        text, record = view
        if not find_model_in_text(label, text):
            shows = "запитану модель" if find_model_in_text(model, text) else "жодну з двох моделей"
            result.label_conflicts.append(
                f"{page.url}: мітка {page.label_model} за URL, а заголовок сторінки показує {shows}"
            )
            continue
        decision = decide_identity(model, evidence_for(record, catalog), gtins)
        result.pairs.append(
            PairOutcome(
                query_model=golden.model,
                url=page.url,
                label_model=page.label_model,
                positive=label.core == model.core,
                verdict=decision.verdict.value,
                rule=decision.rule,
            )
        )


async def foreign_sources(
    container: Container, golden: GoldenModel, model: ModelId, answer: ProductAnswer, result: ModelResult
) -> None:
    negatives = [normalize_model(n.model, golden.brand) for n in golden.hard_negatives]
    negative_urls = {
        p.url for p in golden.labeled_pages if normalize_model(p.label_model, golden.brand).core != model.core
    }
    for source in answer.sources:
        url = source.url or ""
        suspected = url in negative_urls or (
            any(slug_names(n, url) for n in negatives) and not slug_names(model, url)
        )
        if not suspected:
            continue
        view = await page_view(container, url)
        text = view[0] if view else ""
        if find_model_in_text(model, text) and not any(find_model_in_text(n, text) for n in negatives):
            result.label_conflicts.append(
                f"{url}: URL вказує на сусідню модель, але сторінка показує {golden.model}"
            )
            continue
        result.foreign_urls.append(url)


async def evaluate_model(container: Container, golden: GoldenModel, registry: DomainRegistry) -> ModelResult:
    model = normalize_model(golden.model, golden.brand)
    started = time.monotonic()
    try:
        answer = await container.products.answer(
            ProductQuery(brand=golden.brand, model=golden.model, intent=Intent.ALL, refresh=True)
        )
    except Exception as exc:
        log.exception("eval_answer_failed", model=golden.model)
        return ModelResult(
            golden, None, time.monotonic() - started, 0.0, error=f"{type(exc).__name__}: {exc}"
        )
    result = ModelResult(golden, answer, time.monotonic() - started, answer.total_cost_usd)
    await foreign_sources(container, golden, model, answer, result)
    result.compared, result.correct, result.mismatches = compare_specs(
        golden, answer, get_attribute_catalog()
    )
    domains = {s.domain for s in answer.sources}
    strong = any((c := registry.get(d)) is not None and c.source_type in STRONG for d in domains)
    result.coverage_ok = len(domains) >= 3 and strong
    await evaluate_pairs(container, golden, model, result)
    return result


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def _fmt(value: float | None, percent: bool = True) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.1f}%" if percent else f"{value:.3f}"


def _status(value: float | None, target: float, higher_is_better: bool = True) -> str:
    if value is None:
        return "немає даних"
    ok = value >= target if higher_is_better else value <= target
    return "досягнуто" if ok else "НЕ досягнуто"


def render_report(
    results: list[ModelResult], stats: FetchStats, mode: str, registry: DomainRegistry, notes: list[str]
) -> str:
    pairs = [p for r in results for p in r.pairs]
    accepted = {Verdict.SAME.value, Verdict.SAME_VARIANT.value}
    tp = sum(1 for p in pairs if p.positive and p.verdict in accepted)
    fn = sum(1 for p in pairs if p.positive and p.verdict not in accepted)
    fp = sum(1 for p in pairs if not p.positive and p.verdict in accepted)
    tn = sum(1 for p in pairs if not p.positive and p.verdict not in accepted)
    judged = sum(1 for p in pairs if p.verdict == Verdict.NEEDS_JUDGMENT.value)
    answered = [r for r in results if r.answer is not None]
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    foreign = _ratio(sum(1 for r in answered if r.foreign_urls), len(answered))
    accuracy = _ratio(sum(r.correct for r in answered), sum(r.compared for r in answered))
    coverage = _ratio(sum(1 for r in answered if r.coverage_ok), len(answered))
    latencies = sorted(r.latency_s for r in answered)
    p50 = statistics.median(latencies) if latencies else None
    p95 = latencies[min(len(latencies) - 1, round(0.95 * (len(latencies) - 1)))] if latencies else None
    mean_cost = statistics.mean(r.cost_usd for r in answered) if answered else None
    rates = stats.rates()
    top = {
        d: v
        for d, v in rates.items()
        if (c := registry.get(d)) is not None and c.source_type == SourceType.TOP_RETAILER
    }
    top_rate = _ratio(sum(ok for ok, _ in top.values()), sum(total for _, total in top.values()))

    lines = [
        f"# Eval {datetime.now(UTC).date().isoformat()} ({mode})",
        "",
        f"Моделей у golden set: {len(results)}; з відповіддю: {len(answered)}; "
        f"пар для ідентифікації: {len(pairs)}.",
        "Еталон (`data/golden/*.yaml`) позначено `needs_review: true`: його ще не підтвердила людина, тому "
        "метрики попередні.",
        "",
        "## Підсумок проти цілей",
        "",
        "| Метрика | Значення | Ціль | Статус |",
        "|---|---|---|---|",
        f"| Precision ідентифікації | {_fmt(precision)} (TP {tp}, FP {fp}) | ≥ 99% | "
        f"{_status(precision, TARGETS['precision'])} |",
        f"| Recall ідентифікації | {_fmt(recall)} (TP {tp}, FN {fn}) | ≥ 85% | "
        f"{_status(recall, TARGETS['recall'])} |",
        f"| Частка пар, що дійшли до кроку 5 (судження) | {_fmt(_ratio(judged, len(pairs)))} "
        f"({judged}/{len(pairs)}) | якомога менше | — |",
        f"| Відповіді з даними чужої моделі | {_fmt(foreign)} | ≤ 1% | "
        f"{_status(foreign, TARGETS['foreign_share'], higher_is_better=False)} |",
        f"| Точність критичних атрибутів | {_fmt(accuracy)} "
        f"({sum(r.correct for r in answered)}/{sum(r.compared for r in answered)}) | ≥ 95% | "
        f"{_status(accuracy, TARGETS['attribute_accuracy'])} |",
        f"| Покриття (≥3 джерела, ≥1 виробник/топ-ритейлер) | {_fmt(coverage)} | 100% | "
        f"{_status(coverage, TARGETS['coverage'])} |",
        f"| Успішність фетчу топ-ритейлерів | {_fmt(top_rate)} | ≥ 90% | "
        f"{_status(top_rate, TARGETS['fetch_success_top'])} |",
        f"| Latency p50 / p95 | {_fmt(p50, False)} s / {_fmt(p95, False)} s | — | — |",
        f"| Середня вартість запиту | ${_fmt(mean_cost, False)} | ≤ $0.01 | "
        f"{_status(mean_cost, 0.01, higher_is_better=False)} |",
        "",
        f"Негативні пари не прийняті: {tn}. Конфліктів міток (виключено): "
        f"{sum(len(r.label_conflicts) for r in results)}.",
        "",
        "## По моделях",
        "",
        "| Модель | Specs (verified/disputed) | Offers | Reviews | Джерел | Покриття | Атрибути | Чужі URL | "
        "needs_judgment | Latency, s | Помилка |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        a = r.answer
        lines.append(
            f"| {r.golden.brand} {r.golden.model} | "
            f"{len(a.specs) if a else 0}/{len(a.disputed_specs) if a else 0} | {len(a.offers) if a else 0} | "
            f"{len(a.reviews) if a else 0} | {len({s.domain for s in a.sources}) if a else 0} | "
            f"{'так' if r.coverage_ok else 'ні'} | {r.correct}/{r.compared} | {len(r.foreign_urls)} | "
            f"{len(a.needs_judgment) if a else 0} | {r.latency_s:.1f} | {r.error or ''} |"
        )
    lines += ["", "## Розбіжності атрибутів з еталоном", ""]
    for r in results:
        for mismatch in r.mismatches:
            lines.append(f"- {r.golden.model}: {mismatch}")
    lines += ["", "## Помилки ідентифікації", ""]
    for p in pairs:
        wrong = (p.positive and p.verdict not in accepted) or (not p.positive and p.verdict in accepted)
        if wrong:
            lines.append(
                f"- запит {p.query_model}, сторінка моделі {p.label_model}: {p.verdict} ({p.rule}) — {p.url}"
            )
    lines += [
        "",
        "## Конфлікти міток еталону (виключено з метрик, потрібна перевірка людиною)",
        "",
    ]
    for r in results:
        for conflict in r.label_conflicts:
            lines.append(f"- {r.golden.model}: {conflict}")
    lines += ["", "## Чужі джерела у відповідях", ""]
    for r in results:
        for url in r.foreign_urls:
            lines.append(f"- {r.golden.model}: {url}")
    lines += [
        "",
        "## Успішність фетчу по доменах",
        "",
        "| Домен | Успішно | Усього | Частка |",
        "|---|---|---|---|",
    ]
    for domain, (ok, total) in rates.items():
        lines.append(f"| {domain} | {ok} | {total} | {_fmt(_ratio(ok, total))} |")
    if notes:
        lines += ["", "## Примітки прогону", "", *[f"- {n}" for n in notes]]
    lines += ["", "## Нотатки еталону", ""]
    for r in results:
        for note in r.golden.notes:
            lines.append(f"- {r.golden.model}: {note}")
    return "\n".join(lines) + "\n"


def url_index_snapshot_path(cassette: Path) -> Path:
    return cassette.with_name(cassette.name.replace(".jsonl.gz", ".url_index.jsonl.gz"))


def index_patterns(goldens: list[GoldenModel]) -> list[str]:
    patterns = set()
    for golden in goldens:
        core = normalize_model(golden.model, golden.brand).core
        patterns.add(f"%{core[: max(5, len(core) - 3)]}%")
    return sorted(patterns)


async def snapshot_url_index(source_url: str, target_url: str, goldens: list[GoldenModel], path: Path) -> int:
    source = Database(source_url)
    async with source.session() as session:
        rows = (
            await session.execute(
                select(UrlIndexEntry).where(
                    or_(*(UrlIndexEntry.model_token.like(p) for p in index_patterns(goldens)))
                )
            )
        ).scalars()
        data = [
            {
                "url": r.url,
                "domain": r.domain,
                "title": r.title,
                "slug": r.slug,
                "model_token": r.model_token,
                "source": r.source,
                "payload": r.payload,
                "lastmod": r.lastmod.isoformat() if r.lastmod else None,
            }
            for r in rows
        ]
    await source.dispose()
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        for row in data:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return await restore_url_index(target_url, path)


async def restore_url_index(target_url: str, path: Path) -> int:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    for row in rows:
        row["lastmod"] = datetime.fromisoformat(row["lastmod"]) if row["lastmod"] else None
    target = Database(target_url)
    async with target.session() as session:
        for start in range(0, len(rows), 1000):
            await session.execute(
                insert(UrlIndexEntry).values(rows[start : start + 1000]).on_conflict_do_nothing()
            )
    await target.dispose()
    return len(rows)


def latest_cassette(directory: Path) -> Path | None:
    cassettes = sorted(p for p in directory.glob("*.jsonl.gz") if ".url_index." not in p.name)
    return cassettes[-1] if cassettes else None


async def run_eval(mode: str, budget_usd: float, models: list[str], settings: Settings) -> Path:
    registry = get_domain_registry()
    goldens = [g for g in load_golden(settings.data_dir / "golden") if not models or g.model in models]
    if not goldens:
        raise SystemExit("no golden files in data/golden; run `make golden` first")
    cassette_dir = settings.data_dir / "eval" / "cassettes"
    stats = FetchStats(registry)
    notes: list[str] = []
    database_url = await prepare_database(settings.database_url)
    eval_settings = settings.model_copy(update={"database_url": database_url})
    fetch: FetchClient
    redis: Redis
    if mode == "live":
        redis = connect(f"{settings.redis_url.rsplit('/', 1)[0]}/{EVAL_REDIS_DB}")
        await redis.flushdb()
        cassette = cassette_dir / f"{datetime.now(UTC).strftime('%Y-%m-%dT%H%M')}.jsonl.gz"
        fetch = RecordingFetchClient(build_fetch_client(settings, redis, registry), cassette, stats)
        notes.append(f"касета: {cassette.relative_to(ROOT_DIR)}")
        snapshot = url_index_snapshot_path(cassette)
        copied = await snapshot_url_index(settings.database_url, database_url, goldens, snapshot)
        notes.append(
            f"знімок URL-індексу для golden-моделей: {copied} рядків ({snapshot.relative_to(ROOT_DIR)})"
        )
    else:
        cassette_path = latest_cassette(cassette_dir)
        if cassette_path is None:
            raise SystemExit("no recorded cassette; run `make eval-live` once with network access")
        redis = fakeredis.FakeAsyncRedis()
        fetch = ReplayFetchClient(cassette_path, stats)
        notes.append(f"відтворення касети {cassette_path.relative_to(ROOT_DIR)} без мережі")
        snapshot = url_index_snapshot_path(cassette_path)
        if snapshot.exists():
            restored = await restore_url_index(database_url, snapshot)
            notes.append(f"відновлено знімок URL-індексу: {restored} рядків")
    container = build_container(eval_settings, fetch=fetch, redis=redis)
    results: list[ModelResult] = []
    spent = 0.0
    try:
        for golden in goldens:
            if spent >= budget_usd:
                notes.append(f"зупинено на бюджеті ${budget_usd}: витрачено ${spent:.4f}")
                break
            result = await evaluate_model(container, golden, registry)
            spent += result.cost_usd
            results.append(result)
            log.info(
                "eval_model_done",
                model=golden.model,
                latency_s=round(result.latency_s, 1),
                cost=result.cost_usd,
            )
    finally:
        await container.close()
    notes.append(f"сумарна вартість прогону: ${spent:.4f} (ліміт ${budget_usd})")
    report = render_report(results, stats, mode, registry, notes)
    suffix = "" if mode == "live" else "-replay"
    path = settings.reports_dir / f"eval-{datetime.now(UTC).date().isoformat()}{suffix}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report, "utf-8")
    return path


def run() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the pipeline on the golden set")
    parser.add_argument("--mode", choices=["live", "replay"], default="replay")
    parser.add_argument("--budget-usd", type=float, default=2.0)
    parser.add_argument("models", nargs="*")
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings.log_level)
    path = asyncio.run(run_eval(args.mode, args.budget_usd, args.models, settings))
    print(path)
