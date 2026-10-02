import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from picklens.domain import FetchRequest, FetchResult
from picklens.fetch.base import FetchClient
from picklens.fetch.queue import failed_result
from picklens.registry import DomainRegistry, domain_of


def request_key(request: FetchRequest) -> str:
    raw = json.dumps([request.method, request.url, request.body, request.binary], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class FetchStats:
    def __init__(self, registry: DomainRegistry) -> None:
        self._registry = registry
        self.ok: dict[str, int] = defaultdict(int)
        self.total: dict[str, int] = defaultdict(int)

    def add(self, request: FetchRequest, result: FetchResult) -> None:
        config = self._registry.for_url(request.url)
        domain = config.domain if config else domain_of(request.url)
        self.total[domain] += 1
        if result.ok or result.status in (404, 410):
            self.ok[domain] += 1

    def rates(self) -> dict[str, tuple[int, int]]:
        return {d: (self.ok[d], self.total[d]) for d in sorted(self.total)}


class RecordingFetchClient:
    def __init__(self, inner: FetchClient, cassette: Path, stats: FetchStats) -> None:
        self._inner = inner
        self._cassette = cassette
        self._stats = stats
        cassette.parent.mkdir(parents=True, exist_ok=True)

    async def fetch(self, request: FetchRequest) -> FetchResult:
        result = await self._inner.fetch(request)
        self._stats.add(request, result)
        line = json.dumps({"key": request_key(request), "result": result.model_dump(mode="json")})
        with gzip.open(self._cassette, "at", encoding="utf-8") as handle:
            handle.write(line + "\n")
        return result

    async def close(self) -> None:
        await self._inner.close()


class ReplayFetchClient:
    def __init__(self, cassette: Path, stats: FetchStats) -> None:
        self._entries: dict[str, list[FetchResult]] = defaultdict(list)
        self._positions: dict[str, int] = defaultdict(int)
        self._stats = stats
        with gzip.open(cassette, "rt", encoding="utf-8") as handle:
            for line in handle:
                item = json.loads(line)
                self._entries[item["key"]].append(FetchResult.model_validate(item["result"]))

    async def fetch(self, request: FetchRequest) -> FetchResult:
        key = request_key(request)
        recorded = self._entries.get(key)
        if not recorded:
            result = failed_result(request, "not_in_cassette")
        else:
            position = min(self._positions[key], len(recorded) - 1)
            self._positions[key] += 1
            result = recorded[position]
        self._stats.add(request, result)
        return result

    async def close(self) -> None:
        return None
