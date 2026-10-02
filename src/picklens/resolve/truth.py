import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from picklens.extract.attributes import AttributeCatalog


@dataclass(frozen=True)
class Fact:
    key: str
    label: str
    value_text: str
    value_num: float | None
    unit: str | None
    domain: str
    source_url: str
    fetched_at: datetime
    extractor: str
    raw_snippet: str
    copy_group: str | None = None


@dataclass
class ValueCluster:
    value_text: str
    value_num: float | None
    unit: str | None
    label: str
    facts: list[Fact] = field(default_factory=list)
    support: float = 0.0
    confidence: float = 0.0

    def matches(self, fact: Fact, catalog: AttributeCatalog) -> bool:
        if self.value_num is not None and fact.value_num is not None:
            return self.unit == fact.unit and catalog.numbers_agree(self.value_num, fact.value_num, fact.unit)
        return _text_key(self.value_text) == _text_key(fact.value_text)


@dataclass
class Resolution:
    key: str
    label: str
    value_text: str
    value_num: float | None
    unit: str | None
    confidence: float
    status: str
    sources: list[dict[str, object]]
    alternatives: list[dict[str, object]]
    reasons: list[str]


@dataclass(frozen=True)
class TruthParams:
    iterations: int = 10
    prior_weight: float = 5.0
    conflict_penalty: float = 0.2
    confidence_threshold: float = 0.8
    strong_trust: float = 0.85


def _text_key(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split()).strip(" .")


def _source_id(fact: Fact) -> str:
    return fact.domain


def _group_id(fact: Fact) -> str:
    return f"copy:{fact.copy_group}" if fact.copy_group else f"source:{_source_id(fact)}"


def cluster_facts(facts: list[Fact], catalog: AttributeCatalog) -> list[ValueCluster]:
    clusters: list[ValueCluster] = []
    for fact in sorted(facts, key=lambda f: (f.value_num is None, f.fetched_at), reverse=False):
        for cluster in clusters:
            if cluster.matches(fact, catalog):
                cluster.facts.append(fact)
                break
        else:
            clusters.append(ValueCluster(fact.value_text, fact.value_num, fact.unit, fact.label, [fact]))
    return clusters


def _support(cluster: ValueCluster, trust: dict[str, float]) -> float:
    groups: dict[str, float] = {}
    for fact in cluster.facts:
        group = _group_id(fact)
        groups[group] = max(groups.get(group, 0.0), trust[_source_id(fact)])
    return 1.0 - math.prod(1.0 - t for t in groups.values())


def truth_find(
    facts_by_key: dict[str, list[Fact]],
    priors: dict[str, float],
    catalog: AttributeCatalog,
    params: TruthParams = TruthParams(),
) -> tuple[dict[str, list[ValueCluster]], dict[str, float]]:
    clusters_by_key = {key: cluster_facts(facts, catalog) for key, facts in facts_by_key.items() if facts}
    trust = dict(priors)
    for _ in range(params.iterations):
        for clusters in clusters_by_key.values():
            for cluster in clusters:
                cluster.support = _support(cluster, trust)
            for cluster in clusters:
                strongest_rival = max((c.support for c in clusters if c is not cluster), default=0.0)
                cluster.confidence = cluster.support * (1.0 - params.conflict_penalty * strongest_rival)
        claimed: dict[str, list[float]] = defaultdict(list)
        for clusters in clusters_by_key.values():
            for cluster in clusters:
                for source in {_source_id(f) for f in cluster.facts}:
                    claimed[source].append(cluster.confidence)
        updated = {
            source: (priors[source] * params.prior_weight + sum(claimed.get(source, [])))
            / (params.prior_weight + len(claimed.get(source, [])))
            for source in priors
        }
        delta = max((abs(updated[s] - trust[s]) for s in trust), default=0.0)
        trust = updated
        if delta < 1e-4:
            break
    return clusters_by_key, trust


def _sources(cluster: ValueCluster, trust: dict[str, float]) -> list[dict[str, object]]:
    return [
        {
            "url": f.source_url,
            "domain": f.domain,
            "fetched_at": f.fetched_at.isoformat(),
            "extractor": f.extractor,
            "raw_snippet": f.raw_snippet,
            "trust": round(trust[_source_id(f)], 3),
            "copy_group": f.copy_group,
        }
        for f in sorted(cluster.facts, key=lambda f: -trust[_source_id(f)])
    ]


def resolve_attributes(
    facts_by_key: dict[str, list[Fact]],
    priors: dict[str, float],
    catalog: AttributeCatalog,
    params: TruthParams = TruthParams(),
) -> tuple[list[Resolution], dict[str, float]]:
    clusters_by_key, trust = truth_find(facts_by_key, priors, catalog, params)
    resolutions: list[Resolution] = []
    for key, clusters in clusters_by_key.items():
        ranked = sorted(clusters, key=lambda c: c.confidence, reverse=True)
        winner = ranked[0]
        representative = max(winner.facts, key=lambda f: (trust[_source_id(f)], f.fetched_at))
        reasons: list[str] = []
        if winner.confidence < params.confidence_threshold:
            reasons.append(f"confidence {winner.confidence:.2f} < {params.confidence_threshold}")
        winner_strong = {f.domain for f in winner.facts if priors[_source_id(f)] >= params.strong_trust}
        for rival in ranked[1:]:
            rival_strong = {f.domain for f in rival.facts if priors[_source_id(f)] >= params.strong_trust}
            if winner_strong and rival_strong:
                reasons.append(
                    f"strong sources disagree: {sorted(winner_strong)} say {winner.value_text}, "
                    f"{sorted(rival_strong)} say {rival.value_text}"
                )
            elif rival_strong:
                reasons.append(
                    f"strong source {sorted(rival_strong)} says {rival.value_text}, "
                    f"outvoted by weaker sources saying {winner.value_text}"
                )
        resolutions.append(
            Resolution(
                key=key,
                label=representative.label,
                value_text=representative.value_text,
                value_num=representative.value_num,
                unit=representative.unit,
                confidence=round(winner.confidence, 4),
                status="disputed" if reasons else "resolved",
                sources=_sources(winner, trust),
                alternatives=[
                    {
                        "value_text": c.value_text,
                        "value_num": c.value_num,
                        "unit": c.unit,
                        "confidence": round(c.confidence, 4),
                        "sources": _sources(c, trust),
                    }
                    for c in ranked[1:]
                ],
                reasons=reasons,
            )
        )
    return resolutions, trust
