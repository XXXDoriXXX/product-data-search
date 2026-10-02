from typing import Any, Protocol

from pydantic import BaseModel, Field

from picklens.domain import Verdict


class IdentityQuestion(BaseModel):
    query_brand: str
    query_model: str
    candidate: dict[str, Any]
    evidence: list[str] = Field(default_factory=list)


class IdentityAnswer(BaseModel):
    verdict: Verdict
    evidence: list[str] = Field(default_factory=list)


class LLMProvider(Protocol):
    name: str
    decides_on_server: bool

    async def judge_identity(self, question: IdentityQuestion) -> IdentityAnswer | None: ...

    async def extract(self, page_markdown: str, schema: dict[str, Any]) -> dict[str, Any] | None: ...
