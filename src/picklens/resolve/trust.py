from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from picklens.config import get_settings
from picklens.domain import SourceType
from picklens.registry import DomainRegistry, get_domain_registry


@dataclass(frozen=True)
class LearningParams:
    prior_weight: float = 5.0
    truthfinder_prior_weight: float = 5.0
    truthfinder_iterations: int = 10
    conflict_penalty: float = 0.2


@dataclass
class TrustPriors:
    by_source_type: dict[SourceType, float]
    by_domain: dict[str, float]
    not_for_specs: frozenset[SourceType]
    learning: LearningParams
    registry: DomainRegistry

    @classmethod
    def load(cls, path: Path, registry: DomainRegistry) -> "TrustPriors":
        raw: dict[str, Any] = yaml.safe_load(path.read_text("utf-8"))
        return cls(
            by_source_type={SourceType(k): float(v) for k, v in raw["by_source_type"].items()},
            by_domain={k: float(v) for k, v in (raw.get("by_domain") or {}).items()},
            not_for_specs=frozenset(SourceType(s) for s in raw.get("not_for_specs") or []),
            learning=LearningParams(**(raw.get("learning") or {})),
            registry=registry,
        )

    def source_type(self, domain: str) -> SourceType:
        config = self.registry.get(domain)
        return config.source_type if config else SourceType.SMALL_SHOP

    def prior(self, domain: str) -> float:
        if domain in self.by_domain:
            return self.by_domain[domain]
        return self.by_source_type.get(self.source_type(domain), self.by_source_type[SourceType.SMALL_SHOP])

    def usable_for_specs(self, domain: str) -> bool:
        return self.source_type(domain) not in self.not_for_specs

    def learned(self, domain: str, confirmed: int, refuted: int) -> float:
        weight = self.learning.prior_weight
        return (self.prior(domain) * weight + confirmed) / (weight + confirmed + refuted)


@lru_cache
def get_trust_priors() -> TrustPriors:
    return TrustPriors.load(get_settings().data_dir / "source_trust.yaml", get_domain_registry())
