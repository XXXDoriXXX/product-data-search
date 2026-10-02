import argparse
import asyncio
import re
from collections import Counter
from pathlib import Path

from picklens.config import get_settings
from picklens.domain import Intent, SearchHit, SourceType
from picklens.eval.golden import (
    GoldenModel,
    GoldenSpec,
    HardNegative,
    LabeledPage,
    load_golden,
    read_seed_models,
    save_golden,
)
from picklens.extract.attributes import get_attribute_catalog
from picklens.identity.gtin import normalize_gtins
from picklens.identity.matcher import decide_identity
from picklens.identity.normalizer import ModelId, find_model_in_text, model_like_tokens, normalize_model
from picklens.observability import configure_logging, get_logger
from picklens.query.parser import extract_model_string
from picklens.registry import domain_of, get_domain_registry
from picklens.search.base import ProviderUnavailable
from picklens.search.providers import SearxngProvider, UrlIndexProvider
from picklens.search.sitemap_crawler import slug_of
from picklens.service.container import Container, build_container
from picklens.service.orchestrator import evidence_for
from picklens.sites.registry import get_adapter_registry

log = get_logger(__name__)
MAX_NEGATIVES = 3
MAX_PAGES_PER_LABEL = 5


def slug_mentions(model: ModelId, url: str) -> bool:
    return bool(find_model_in_text(model, re.sub(r"[/_\-+.]+", " ", slug_of(url))))


def sibling_cores(model: ModelId, hits: list[SearchHit]) -> tuple[Counter[str], dict[str, SearchHit]]:
    counts: Counter[str] = Counter()
    evidence: dict[str, SearchHit] = {}
    for hit in hits:
        tokens = model_like_tokens(hit.title)
        spaced = extract_model_string(hit.title)
        if spaced:
            tokens.append(spaced)
        for token in tokens:
            other = normalize_model(token, model.brand)
            core = other.core
            shared = len(_common_prefix(core, model.core))
            truncated_or_extended = core.startswith(model.core) or model.core.startswith(core)
            if (
                truncated_or_extended
                or shared < max(4, len(model.core) - 4)
                or abs(len(core) - len(model.core)) > 2
            ):
                continue
            counts[core] += 1
            evidence.setdefault(core, hit)
    return counts, evidence


def _common_prefix(a: str, b: str) -> str:
    size = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        size += 1
    return a[:size]


async def _safe_search(searx: SearxngProvider, query: str) -> list[SearchHit]:
    try:
        return await searx.search(query, limit=30)
    except ProviderUnavailable as exc:
        log.warning("golden_search_unavailable", query=query, error=str(exc))
        return []


async def apply_reference(container: Container, model: ModelId, url: str, golden: GoldenModel) -> bool:
    adapter = get_adapter_registry().for_url(url)
    catalog = get_attribute_catalog()
    page = await container.fetch.fetch(adapter.product_request(url))
    if not page.ok:
        golden.notes.append(f"manufacturer page {url} not fetched: {page.status or page.error}")
        return False
    record = await adapter.extract(url, page, container.fetch)
    if record is None:
        return False
    decision = decide_identity(model, evidence_for(record, catalog))
    if not decision.accepted:
        golden.notes.append(f"{url}: identity {decision.verdict.value} ({decision.rule})")
        return False
    for spec in record.specs:
        for value in catalog.normalize(spec.label, spec.value):
            if value.key in catalog.critical_keys and value.key not in golden.specs:
                golden.specs[value.key] = GoldenSpec(
                    label=value.label, value=value.value_text, value_num=value.value_num, unit=value.unit
                )
    gtins = sorted(normalize_gtins(record.gtins))
    golden.ean = golden.ean or (gtins[0] if gtins else None)
    golden.manufacturer_url = golden.manufacturer_url or url
    return bool(golden.specs)


async def refresh_reference_specs(container: Container, out_dir: Path, models: list[str]) -> None:
    for golden in load_golden(out_dir):
        if (models and golden.model not in models) or not golden.manufacturer_url:
            continue
        model = normalize_model(golden.model, golden.brand)
        golden.specs = {}
        golden.ean = None
        golden.notes = [n for n in golden.notes if "critical specs" not in n]
        if not await apply_reference(container, model, golden.manufacturer_url, golden):
            golden.notes.append("manufacturer page found but no critical specs extracted")
        save_golden(out_dir, golden)
        log.info("golden_specs_refreshed", model=golden.model, specs=len(golden.specs), ean=golden.ean)


async def manufacturer_reference(
    container: Container, model: ModelId, searx: SearxngProvider, discovered: list[str]
) -> GoldenModel:
    golden = GoldenModel(brand=model.brand or "", model=model.raw)
    registry = get_domain_registry()
    adapters = get_adapter_registry()
    candidates: list[str] = list(discovered)
    for config in registry.manufacturers_for(model.brand or ""):
        adapter = adapters.for_domain(config.domain)
        if adapter is not None:
            candidates += [h.url for h in await adapter.search(model, Intent.SPECS, container.fetch)]
        for hit in await _safe_search(searx, f"site:{config.domain} {model.core}"):
            path_ok = not config.path_prefix or re.sub(r"^https?://[^/]+", "", hit.url).startswith(
                config.path_prefix
            )
            if domain_of(hit.url).endswith(config.domain) and path_ok:
                candidates.append(hit.url)
    if not candidates:
        golden.notes.append("manufacturer page not found by discovery, site adapter or site search")
    for url in list(dict.fromkeys(candidates))[:6]:
        if await apply_reference(container, model, url, golden):
            break
    if golden.manufacturer_url and not golden.specs:
        golden.notes.append("manufacturer page found but no critical specs extracted")
    return golden


def slug_text(url: str) -> str:
    return re.sub(r"[/_\-+.]+", " ", slug_of(url))


async def build_one(container: Container, searx: SearxngProvider, brand: str, raw_model: str) -> GoldenModel:
    model = normalize_model(raw_model, brand)
    discovery = await container.discovery.discover(model, Intent.ALL)
    manufacturer_urls = [c.url for c in discovery.candidates if c.source_type == SourceType.MANUFACTURER]
    golden = await manufacturer_reference(container, model, searx, manufacturer_urls)

    neighbour_hits = [
        SearchHit(url=c.url, title=f"{c.title} {slug_text(c.url)}", provider=c.channel)
        for c in discovery.candidates
    ]
    for prefix_cut in (2, 3):
        prefix = model.core[:-prefix_cut]
        indexed = await UrlIndexProvider(container.db).search_core(prefix, limit=50)
        neighbour_hits += [SearchHit(url=h.url, title=slug_text(h.url), provider=h.provider) for h in indexed]
        neighbour_hits += await _safe_search(searx, f"{model.brand} {prefix}")
    counts, evidence = sibling_cores(model, neighbour_hits)
    for name, _ in counts.most_common(MAX_NEGATIVES):
        hit = evidence[name]
        golden.hard_negatives.append(
            HardNegative(
                model=name,
                evidence_url=hit.url,
                evidence_title=hit.title,
                verified_exists=False,
            )
        )
    if not golden.hard_negatives:
        golden.notes.append("no neighbouring models found by search, URL index or discovered pages")

    def unambiguous(url: str) -> bool:
        tokens = [SearchHit(url=url, title=slug_text(url), provider="slug")]
        return not sibling_cores(model, tokens)[0]

    positives = [c.url for c in discovery.candidates if slug_mentions(model, c.url) and unambiguous(c.url)]
    golden.labeled_pages += [
        LabeledPage(url=url, label_model=model.raw) for url in positives[: MAX_PAGES_PER_LABEL * 2]
    ]
    for negative in golden.hard_negatives:
        other = normalize_model(negative.model, model.brand)
        hits = await _safe_search(searx, f"{model.brand} {other.full}")
        hits += await UrlIndexProvider(container.db).search_core(other.core)
        pages = [
            h.url
            for h in hits
            if slug_mentions(other, h.url) and not slug_mentions(model, h.url) and other.core != model.core
        ]
        pages = list(dict.fromkeys(pages))[:MAX_PAGES_PER_LABEL]
        negative.verified_exists = bool(pages) or slug_mentions(other, negative.evidence_url)
        golden.labeled_pages += [LabeledPage(url=url, label_model=negative.model) for url in pages]
    return golden


async def main(models: list[str], out_dir: Path, specs_only: bool) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    container = build_container(settings)
    if specs_only:
        try:
            await refresh_reference_specs(container, out_dir, models)
        finally:
            await container.close()
        return
    searx = next(p for p in container.serp_providers if isinstance(p, SearxngProvider))
    seeds = read_seed_models(settings.data_dir / "seed_models.txt")
    try:
        for brand, raw_model in seeds:
            if models and raw_model not in models:
                continue
            golden = await build_one(container, searx, brand, raw_model)
            path = save_golden(out_dir, golden)
            log.info(
                "golden_written",
                path=str(path),
                specs=len(golden.specs),
                negatives=len(golden.hard_negatives),
                pages=len(golden.labeled_pages),
            )
    finally:
        await container.close()


def run() -> None:
    parser = argparse.ArgumentParser(
        description="Build golden-set drafts (needs_review: true) from the live web"
    )
    parser.add_argument("models", nargs="*")
    parser.add_argument("--out", type=Path, default=get_settings().data_dir / "golden")
    parser.add_argument(
        "--specs-only", action="store_true", help="Re-extract reference specs from the saved manufacturer_url"
    )
    args = parser.parse_args()
    asyncio.run(main(args.models, args.out, args.specs_only))
