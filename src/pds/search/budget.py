from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from pds.config import get_settings
from pds.db.models import ProviderUsage, SerpCache
from pds.db.session import Database
from pds.domain import SearchHit


class ProviderLimits(BaseModel):
    enabled: bool = True
    monthly_requests: int | None = None
    monthly_usd: float | None = None
    cost_per_query_usd: float = 0.0
    max_queries_per_request: int | None = None
    count_attempts: bool = False
    min_interval_s: float | None = None
    captcha_cooldown_s: int = 3600
    engines: list[str] = []


class ProvidersConfig(BaseModel):
    search: dict[str, ProviderLimits]
    unblocker: ProviderLimits = ProviderLimits(enabled=False)

    @classmethod
    def load(cls, path: Path) -> "ProvidersConfig":
        raw: dict[str, Any] = yaml.safe_load(path.read_text("utf-8"))
        return cls.model_validate(raw)

    def limits(self, provider: str) -> ProviderLimits:
        return self.search.get(provider, ProviderLimits())


@lru_cache
def get_providers_config() -> ProvidersConfig:
    return ProvidersConfig.load(get_settings().providers_file)


def current_month(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y-%m")


class BudgetLedger:
    def __init__(self, db: Database, config: ProvidersConfig) -> None:
        self._db = db
        self._config = config

    async def usage(self, provider: str) -> tuple[int, Decimal]:
        async with self._db.session() as session:
            row = await session.get(ProviderUsage, (provider, current_month()))
        if row is None:
            return 0, Decimal("0")
        return row.requests, row.cost_usd

    async def allows(self, provider: str, cost_usd: float) -> bool:
        limits = self._config.limits(provider)
        if not limits.enabled:
            return False
        requests, spent = await self.usage(provider)
        if limits.monthly_requests is not None and requests + 1 > limits.monthly_requests:
            return False
        return not (
            limits.monthly_usd is not None
            and spent + Decimal(str(cost_usd)) > Decimal(str(limits.monthly_usd))
        )

    def counts_attempts(self, provider: str) -> bool:
        return self._config.limits(provider).count_attempts

    async def reserve(self, provider: str) -> bool:
        limits = self._config.limits(provider)
        if not limits.enabled or limits.monthly_requests == 0:
            return False
        first = insert(ProviderUsage).values(
            provider=provider, month=current_month(), requests=1, cost_usd=Decimal("0")
        )
        below_limit = (
            None if limits.monthly_requests is None else ProviderUsage.requests < limits.monthly_requests
        )
        counted = first.on_conflict_do_update(
            index_elements=[ProviderUsage.provider, ProviderUsage.month],
            set_={"requests": ProviderUsage.requests + 1},
            where=below_limit,
        ).returning(ProviderUsage.requests)
        async with self._db.session() as session:
            return (await session.execute(counted)).scalar_one_or_none() is not None

    async def record(self, provider: str, cost_usd: float) -> None:
        cost = Decimal(str(cost_usd))
        statement = insert(ProviderUsage).values(
            provider=provider, month=current_month(), requests=1, cost_usd=cost
        )
        statement = statement.on_conflict_do_update(
            index_elements=[ProviderUsage.provider, ProviderUsage.month],
            set_={
                "requests": ProviderUsage.requests + 1,
                "cost_usd": ProviderUsage.cost_usd + cost,
            },
        )
        async with self._db.session() as session:
            await session.execute(statement)


class SerpCacheStore:
    def __init__(self, db: Database, ttl: timedelta) -> None:
        self._db = db
        self._ttl = ttl

    async def get(self, provider: str, query: str) -> list[SearchHit] | None:
        async with self._db.session() as session:
            row = (
                await session.execute(
                    select(SerpCache).where(
                        SerpCache.provider == provider,
                        SerpCache.query == query,
                        SerpCache.expires_at > datetime.now(UTC),
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return [SearchHit.model_validate(item) for item in row.results]

    async def put(self, provider: str, query: str, hits: list[SearchHit]) -> None:
        now = datetime.now(UTC)
        payload = [hit.model_dump(mode="json") for hit in hits]
        statement = insert(SerpCache).values(
            provider=provider, query=query, results=payload, created_at=now, expires_at=now + self._ttl
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_serp_cache",
            set_={"results": payload, "created_at": now, "expires_at": now + self._ttl},
        )
        async with self._db.session() as session:
            await session.execute(statement)
