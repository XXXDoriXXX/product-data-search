from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://pds:pds@localhost:55432/pds"
    redis_url: str = "redis://localhost:56379/0"

    data_dir: Path = ROOT_DIR / "data"
    config_dir: Path = ROOT_DIR / "config"
    reports_dir: Path = ROOT_DIR / "reports"

    llm_provider: Literal["agent", "anthropic", "gemini", "ollama"] = "agent"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-haiku-4-5-20251001"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b-instruct"

    serper_api_key: str | None = None
    brave_api_key: str | None = None
    brightdata_api_key: str | None = None
    brightdata_zone: str = "serp_api1"
    searxng_url: str | None = "http://localhost:58888"
    geocoder_url: str = "https://nominatim.openstreetmap.org/search"
    overpass_urls: list[str] = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
    ]

    map_downloads: dict[str, str] = {
        "UA": "https://download.geofabrik.de/europe/ukraine-latest.osm.pbf",
        "PL": "https://download.geofabrik.de/europe/poland-latest.osm.pbf",
    }

    fetch_mode: Literal["local", "queue"] = "local"
    fetch_timeout_s: float = 25.0
    fetch_max_level: int = 3
    fetch_concurrency: int = 6
    http_concurrency: int = 32
    browser_enabled: bool = True
    respect_robots: bool = True
    unblocker_url: str | None = None
    unblocker_api_key: str | None = None
    unblocker_cost_per_request_usd: float = 0.0015

    proxy_mode: Literal["direct", "static", "rotating"] = "direct"
    proxy_urls: list[str] = Field(default_factory=list)
    proxy_rotating_template: str | None = None
    proxy_cost_per_gb_usd: float = 0.0

    specs_ttl_hours: float = 24 * 30
    offers_ttl_hours: float = 6
    in_stock_offers_ttl_hours: float = 1
    reviews_ttl_hours: float = 24 * 7
    request_timeout_s: float = 150
    batch_concurrency: int = 6
    watch_concurrency: int = 3
    serp_cache_days: float = 7

    min_valid_sources: int = 3
    max_pages_per_request: int = 12
    max_offer_pages_per_request: int = 30

    review_confidence_threshold: float = 0.8
    strong_source_trust: float = 0.85

    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_url: str = "http://localhost:8000"
    api_keys: str = ""
    public_url: str = ""
    log_level: str = "INFO"

    @property
    def domains_dir(self) -> Path:
        return self.config_dir / "domains"

    @property
    def providers_file(self) -> Path:
        return self.config_dir / "providers.yaml"


@lru_cache
def get_settings() -> Settings:
    return Settings()
