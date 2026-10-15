import re
from dataclasses import dataclass, field

from picklens.domain import Verdict
from picklens.identity.gtin import normalize_gtins
from picklens.identity.normalizer import (
    ModelId,
    compact,
    find_model_in_text,
    model_like_tokens,
    normalize_model,
)
from picklens.identity.rules import BrandCatalog, BrandRules, get_brand_catalog
from picklens.query.parser import extract_model_string

SERIES_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,6})[\s-]+$")
NOT_SERIES_PREFIXES = frozenset({"NEW", "LED", "PRO", "MAX", "UA", "EU", "WIFI", "HD", "TV"})
OFFER_SAFE_SUFFIX_KINDS = frozenset({"none", "market", "revision"})
KNOWN_SUFFIX_KINDS = frozenset({"none", "market", "color", "revision"})
LOCAL_MARKET_SUFFIXES = frozenset({"UA"})


@dataclass
class CandidateEvidence:
    url: str
    brand: str | None = None
    structured_models: list[str] = field(default_factory=list)
    gtins: list[str] = field(default_factory=list)
    title: str | None = None
    breadcrumbs: list[str] = field(default_factory=list)
    page_text: str = ""


@dataclass
class IdentityDecision:
    verdict: Verdict
    rule: str
    evidence: list[str]
    candidate_model: str | None = None
    offers_allowed: bool = False

    @property
    def accepted(self) -> bool:
        return self.verdict in (Verdict.SAME, Verdict.SAME_VARIANT)


@dataclass
class _Observation:
    field: str
    suffix: str | None
    text: str


def _structured_ids(
    query: ModelId, values: list[str], rules: BrandRules
) -> tuple[list[_Observation], list[ModelId]]:
    matched: list[_Observation] = []
    others: list[ModelId] = []
    for value in values:
        if not value or not value.strip():
            continue
        hits = find_model_in_text(query, value, rules)
        if hits:
            matched.append(_Observation("structured", hits[0].suffix, value))
            continue
        if compact(value) == query.core:
            matched.append(_Observation("structured", None, value))
            continue
        tokens = model_like_tokens(value) or ([value] if _has_letters_and_digits(value) else [])
        for token in tokens:
            other = normalize_model(token, query.brand)
            if other.core and other.core != query.core:
                others.append(other)
    return matched, others


def _text_observations(query: ModelId, evidence: CandidateEvidence, rules: BrandRules) -> list[_Observation]:
    observations: list[_Observation] = []
    fields: list[tuple[str, str]] = [("title", evidence.title or "")]
    fields += [("breadcrumbs", crumb) for crumb in evidence.breadcrumbs]
    fields.append(("page_text", evidence.page_text))
    for name, text in fields:
        for hit in find_model_in_text(query, text, rules):
            observations.append(_Observation(name, hit.suffix, hit.matched))
    return observations


def _has_letters_and_digits(value: str) -> bool:
    folded = compact(value)
    return len(folded) >= 5 and any(c.isalpha() for c in folded) and any(c.isdigit() for c in folded)


def _other_models_in_title(
    query: ModelId, title: str, rules: BrandRules, ignore_truncated: bool = False
) -> list[str]:
    others: list[str] = []
    tokens = model_like_tokens(title)
    spaced = extract_model_string(title)
    if spaced and spaced not in tokens:
        tokens.append(spaced)
    for token in tokens:
        if find_model_in_text(query, token, rules):
            continue
        core = normalize_model(token, query.brand).core
        truncated = ignore_truncated and core in query.core
        if core and core != query.core and not truncated and _looks_like_sibling(core, query.core):
            others.append(token)
    return others


def _looks_like_sibling(core: str, query_core: str) -> bool:
    prefix = 0
    for a, b in zip(core, query_core, strict=False):
        if a != b:
            break
        prefix += 1
    return prefix >= 2


def _series_prefix(query: ModelId, title: str, rules: BrandRules, catalog: BrandCatalog) -> str | None:
    for match in find_model_in_text(query, title, rules):
        found = SERIES_PREFIX_RE.search(title[: match.start])
        if found is None or found.group(1) in NOT_SERIES_PREFIXES:
            continue
        if query.brand and catalog.mentioned(query.brand, [found.group(1)]):
            continue
        return found.group(1)
    return None


def decide_identity(
    query: ModelId,
    candidate: CandidateEvidence,
    query_gtins: set[str] | None = None,
    catalog: BrandCatalog | None = None,
) -> IdentityDecision:
    catalog = catalog or get_brand_catalog()
    rules = catalog.rules_for(query.brand)
    query_gtins = query_gtins or set()
    evidence: list[str] = []

    candidate_brand = catalog.canonical(candidate.brand) or candidate.brand if candidate.brand else None
    brand_conflict = bool(
        candidate.brand
        and query.brand
        and catalog.brand_key(candidate.brand) != catalog.brand_key(query.brand)
    )
    brand_in_title = bool(query.brand) and catalog.mentioned(
        query.brand or "", [candidate.title or "", *candidate.breadcrumbs]
    )
    candidate_gtins = normalize_gtins(candidate.gtins)
    gtin_match = query_gtins & candidate_gtins
    gtin_conflict = bool(query_gtins and candidate_gtins and not gtin_match)

    if gtin_match:
        evidence.append(f"GTIN {sorted(gtin_match)[0]} matches")
        if brand_conflict:
            evidence.append(f"brand on page is {candidate_brand}, expected {query.brand}")
            return IdentityDecision(Verdict.NEEDS_JUDGMENT, "gtin_match_brand_conflict", evidence)
        return IdentityDecision(Verdict.SAME, "gtin_match", evidence, query.full, offers_allowed=True)

    if brand_conflict and not brand_in_title:
        evidence.append(f"brand on page is {candidate_brand}, {query.brand} is not mentioned")
        return IdentityDecision(Verdict.DIFFERENT, "brand_mismatch", evidence)

    unknown_brand = bool(query.brand) and catalog.canonical(query.brand) is None
    page_texts = [candidate.title or "", *candidate.breadcrumbs, candidate.page_text]
    if unknown_brand and not candidate.brand and not catalog.mentioned(query.brand or "", page_texts):
        evidence.append(f"{query.brand} is not mentioned on the page")
        return IdentityDecision(Verdict.DIFFERENT, "brand_not_on_page", evidence)

    structured_matches, structured_others = _structured_ids(query, candidate.structured_models, rules)
    text_matches = _text_observations(query, candidate, rules)
    title_matched = any(o.field == "title" for o in text_matches)
    observations = structured_matches + [o for o in text_matches if o.field != "page_text"]
    observations += [o for o in text_matches if o.field == "page_text"]

    if not observations:
        others = [m.full for m in structured_others] or _other_models_in_title(
            query, candidate.title or "", rules
        )
        evidence.append(f"model {query.core} is not present in title, specs or breadcrumbs")
        if others:
            evidence.append(f"page identifies itself as {', '.join(sorted(set(others)))}")
        return IdentityDecision(
            Verdict.DIFFERENT, "model_not_on_page", evidence, others[0] if others else None
        )

    if structured_others and not structured_matches:
        other_names = ", ".join(sorted({m.full for m in structured_others}))
        evidence.append(f"structured model field says {other_names}")
        if title_matched:
            evidence.append(f"title mentions {query.core}")
            return IdentityDecision(
                Verdict.NEEDS_JUDGMENT, "structured_title_conflict", evidence, other_names
            )
        evidence.append(f"{query.core} appears only in the page body")
        return IdentityDecision(Verdict.DIFFERENT, "core_mismatch", evidence, other_names)

    if not structured_matches and not title_matched:
        title_others = _other_models_in_title(query, candidate.title or "", rules)
        if title_others:
            evidence.append(f"title names {', '.join(title_others)}; {query.core} appears only in the body")
            return IdentityDecision(Verdict.DIFFERENT, "core_mismatch", evidence, title_others[0])

    if brand_conflict:
        evidence.append(f"brand on page is {candidate_brand}, expected {query.brand}")
        return IdentityDecision(Verdict.NEEDS_JUDGMENT, "brand_conflict", evidence, query.core)

    if all(o.field == "page_text" for o in observations):
        evidence.append(
            f"{query.core} appears only in the page body, not in the title, breadcrumbs or model fields; "
            "the page may be a listing or a redirect"
        )
        return IdentityDecision(Verdict.NEEDS_JUDGMENT, "body_only_mention", evidence, query.core)

    if title_matched and not structured_matches:
        title_siblings = _other_models_in_title(query, candidate.title or "", rules, ignore_truncated=True)
        if title_siblings:
            evidence.append(f"title names {query.core} together with {', '.join(title_siblings)}")
            return IdentityDecision(Verdict.NEEDS_JUDGMENT, "multiple_models_in_title", evidence, query.core)

    prefix = _series_prefix(query, candidate.title or "", rules, catalog)
    if prefix is not None:
        evidence.append(f"page names {prefix} {query.core}; the request has no {prefix} prefix")
        return IdentityDecision(
            Verdict.NEEDS_JUDGMENT, "model_prefix_on_page", evidence, f"{prefix}{query.core}"
        )

    best = observations[0]
    candidate_model = f"{query.core}/{best.suffix}" if best.suffix else query.core
    evidence.append(f"{best.field} contains {best.text.strip()}")

    if gtin_conflict:
        evidence.append(f"GTIN on page {sorted(candidate_gtins)} differs from expected {sorted(query_gtins)}")
        return IdentityDecision(Verdict.NEEDS_JUDGMENT, "gtin_conflict", evidence, candidate_model)

    if best.suffix == query.suffix:
        return IdentityDecision(Verdict.SAME, "mpn_match", evidence, candidate_model, offers_allowed=True)

    query_kind = rules.suffix_kind(query.suffix)
    candidate_kind = rules.suffix_kind(best.suffix)
    evidence.append(f"suffix {query.suffix or '∅'} ({query_kind}) vs {best.suffix or '∅'} ({candidate_kind})")
    if query_kind in KNOWN_SUFFIX_KINDS and candidate_kind in KNOWN_SUFFIX_KINDS:
        offers_allowed = (
            query_kind in OFFER_SAFE_SUFFIX_KINDS
            and candidate_kind in OFFER_SAFE_SUFFIX_KINDS
            and (best.suffix is None or best.suffix in LOCAL_MARKET_SUFFIXES or candidate_kind == "revision")
        )
        return IdentityDecision(
            Verdict.SAME_VARIANT,
            "core_match_known_suffix",
            evidence,
            candidate_model,
            offers_allowed=offers_allowed,
        )
    return IdentityDecision(Verdict.NEEDS_JUDGMENT, "unknown_suffix", evidence, candidate_model)
