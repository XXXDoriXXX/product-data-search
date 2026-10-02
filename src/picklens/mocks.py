import base64
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from picklens.domain import FetchRequest, FetchResult, SearchHit
from picklens.llm.base import IdentityAnswer, IdentityQuestion


class StaticSearchProvider:
    def __init__(
        self,
        name: str,
        results: Mapping[str, list[SearchHit]] | Callable[[str], list[SearchHit]],
        cost_per_query_usd: float = 0.0,
        cacheable: bool = True,
    ) -> None:
        self.name = name
        self.cost_per_query_usd = cost_per_query_usd
        self.cacheable = cacheable
        self._results = results
        self.queries: list[str] = []

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        self.queries.append(query)
        hits = self._results(query) if callable(self._results) else self._results.get(query, [])
        return hits[:limit]


class FixtureFetchClient:
    def __init__(
        self,
        pages: Mapping[str, str | Path | tuple[int, str]] | None = None,
        default_status: int = 404,
    ) -> None:
        self._pages = dict(pages or {})
        self._default_status = default_status
        self.requests: list[FetchRequest] = []

    def add(self, url: str, body: str | Path | tuple[int, str]) -> None:
        self._pages[url] = body

    async def fetch(self, request: FetchRequest) -> FetchResult:
        self.requests.append(request)
        entry = self._pages.get(request.url)
        status = self._default_status
        body = ""
        if isinstance(entry, tuple):
            status, body = entry
        elif isinstance(entry, Path):
            status, body = 200, entry.read_text(encoding="utf-8")
        elif isinstance(entry, str):
            status, body = 200, entry
        if request.binary and body:
            body = base64.b64encode(body.encode("utf-8")).decode("ascii")
        return FetchResult(
            url=request.url,
            final_url=request.url,
            status=status,
            body=body,
            content_type="application/json" if body.lstrip().startswith(("{", "[")) else "text/html",
            level=0,
            fetched_at=datetime.now(UTC),
            bytes_downloaded=len(body.encode()),
            error=None if entry is not None else "not_in_fixtures",
        )

    async def close(self) -> None:
        return None


class ScriptedLLMProvider:
    name = "scripted"
    decides_on_server = True

    def __init__(
        self,
        identity: Callable[[IdentityQuestion], IdentityAnswer | None] | None = None,
        extraction: Callable[[str, dict[str, Any]], dict[str, Any] | None] | None = None,
    ) -> None:
        self._identity = identity
        self._extraction = extraction
        self.identity_calls: list[IdentityQuestion] = []
        self.extraction_calls: list[str] = []

    async def judge_identity(self, question: IdentityQuestion) -> IdentityAnswer | None:
        self.identity_calls.append(question)
        return self._identity(question) if self._identity else None

    async def extract(self, page_markdown: str, schema: dict[str, Any]) -> dict[str, Any] | None:
        self.extraction_calls.append(page_markdown)
        return self._extraction(page_markdown, schema) if self._extraction else None
