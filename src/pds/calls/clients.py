import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Literal, NamedTuple

from pydantic import BaseModel
from sqlalchemy import func, select

from pds.db.models import ApiCall
from pds.db.session import Database

RHYTHM_DAYS = 7
REGULAR_DAYS = 5
USUAL_GAP_FACTOR = 4
MIN_SILENCE = timedelta(hours=3)
MIN_ERRORS = 3
FAILING_SHARE = 0.5
SUMMARY_TTL = timedelta(minutes=1)


class ServicesSummary(BaseModel):
    checked_at: datetime
    services: int
    silent: int
    failing: int


class ClientDay(NamedTuple):
    day: datetime
    longest_gap: timedelta


class ClientHealth(BaseModel):
    client_key: str
    name: str
    state: Literal["ok", "silent", "failing"]
    last_call_at: datetime
    silent_hours: float
    silence_limit_hours: float | None
    calls_last_hour: int
    errors_last_hour: int


def silence_limit(days: Sequence[ClientDay], last_call: datetime) -> timedelta | None:
    recent = [d.longest_gap for d in days if last_call - d.day <= timedelta(days=RHYTHM_DAYS)]
    if len(recent) < REGULAR_DAYS:
        return None
    usual = timedelta(seconds=median(gap.total_seconds() for gap in recent))
    return max(MIN_SILENCE, usual * USUAL_GAP_FACTOR)


def state_of(
    silent: timedelta, limit: timedelta | None, calls: int, errors: int
) -> Literal["ok", "silent", "failing"]:
    if errors >= MIN_ERRORS and errors >= calls * FAILING_SHARE:
        return "failing"
    return "silent" if limit is not None and silent > limit else "ok"


async def clients_health(
    db: Database, names: dict[str, str], now: datetime | None = None
) -> list[ClientHealth]:
    now = now or datetime.now(UTC)
    calls = (
        select(
            ApiCall.client_key,
            ApiCall.created_at,
            ApiCall.is_error,
            (
                ApiCall.created_at
                - func.lag(ApiCall.created_at).over(
                    partition_by=ApiCall.client_key, order_by=ApiCall.created_at
                )
            ).label("gap"),
        )
        .where(ApiCall.client_key.is_not(None), ApiCall.parent_call_id.is_(None), ApiCall.created_at <= now)
        .subquery()
    )
    day = func.date_trunc("day", calls.c.created_at)
    last_hour = calls.c.created_at > now - timedelta(hours=1)
    async with db.session() as session:
        by_day = await session.execute(
            select(calls.c.client_key, day, func.max(calls.c.gap)).group_by(calls.c.client_key, day)
        )
        days: dict[str, list[ClientDay]] = {}
        for key, start, gap in by_day.all():
            days.setdefault(key, []).append(ClientDay(start, gap or timedelta(0)))
        totals = await session.execute(
            select(
                calls.c.client_key,
                func.max(calls.c.created_at),
                func.count().filter(last_hour),
                func.count().filter(last_hour, calls.c.is_error),
            ).group_by(calls.c.client_key)
        )
        found = []
        for key, last_call, recent, errors in totals.all():
            limit = silence_limit(days[key], last_call)
            silent = now - last_call
            found.append(
                ClientHealth(
                    client_key=key,
                    name=names.get(key, key),
                    state=state_of(silent, limit, recent, errors),
                    last_call_at=last_call,
                    silent_hours=round(silent.total_seconds() / 3600, 1),
                    silence_limit_hours=round(limit.total_seconds() / 3600, 1) if limit else None,
                    calls_last_hour=recent,
                    errors_last_hour=errors,
                )
            )
    return sorted(found, key=lambda client: (client.state == "ok", client.name))


class ServicesWatch:
    def __init__(self) -> None:
        self._latest: ServicesSummary | None = None
        self._lock = asyncio.Lock()

    async def summary(self, db: Database) -> ServicesSummary:
        async with self._lock:
            now = datetime.now(UTC)
            if self._latest is None or now - self._latest.checked_at >= SUMMARY_TTL:
                states = [client.state for client in await clients_health(db, {}, now)]
                self._latest = ServicesSummary(
                    checked_at=now,
                    services=len(states),
                    silent=states.count("silent"),
                    failing=states.count("failing"),
                )
            return self._latest
