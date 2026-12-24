from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field

from pds.config import get_settings
from pds.domain import SourceType


class DomainConfig(BaseModel):
    domain: str
    aliases: list[str] = Field(default_factory=list)
    source_type: SourceType
    display_name: str | None = None
    brand: str | None = None
    path_prefix: str | None = None
    start_level: int = 1
    max_level: int = 3
    block_retries: int = 0
    block_retry_delay_s: float = 3.0
    block_pause_s: int = 0
    rps: float = 0.5
    burst: int = 2
    sitemaps: list[str] = Field(default_factory=list)
    product_url_patterns: list[str] = Field(default_factory=list)
    sitemap_url_filters: list[str] = Field(default_factory=list)
    feeds: list[str] = Field(default_factory=list)
    sitemap_max_urls: int = 200000
    use_for_specs: bool = True
    use_for_offers: bool = True
    site_search: bool = True
    adapter: str | None = None


class DomainRegistry:
    def __init__(self, domains: list[DomainConfig]) -> None:
        self._by_domain = {d.domain: d for d in domains}
        self._aliases = {alias: d for d in domains for alias in d.aliases}

    @classmethod
    def load(cls, directory: Path) -> "DomainRegistry":
        configs = []
        for path in sorted(directory.glob("*.yaml")):
            raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            configs.append(DomainConfig.model_validate(raw))
        return cls(configs)

    def all(self) -> list[DomainConfig]:
        return list(self._by_domain.values())

    def get(self, domain: str) -> DomainConfig | None:
        key = normalize_domain(domain)
        return self._by_domain.get(key) or self._aliases.get(key)

    def for_url(self, url: str) -> DomainConfig | None:
        host = normalize_domain(urlsplit(url).hostname or "")
        while host:
            config = self._by_domain.get(host) or self._aliases.get(host)
            if config is not None:
                return config
            if "." not in host:
                return None
            host = host.split(".", 1)[1]
        return None

    def manufacturers_for(self, brand: str) -> list[DomainConfig]:
        brand_key = brand.lower()
        return [
            d
            for d in self._by_domain.values()
            if d.source_type == SourceType.MANUFACTURER and (d.brand or "").lower() == brand_key
        ]


def normalize_domain(host: str) -> str:
    host = host.lower().strip().rstrip(".")
    for prefix in ("www.", "m."):
        if host.startswith(prefix) and "." in host[len(prefix) :]:
            host = host[len(prefix) :]
    return host


def domain_of(url: str) -> str:
    return normalize_domain(urlsplit(url).hostname or "")


@lru_cache
def get_domain_registry() -> DomainRegistry:
    return DomainRegistry.load(get_settings().domains_dir)
