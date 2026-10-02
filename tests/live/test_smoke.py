import json

import httpx
import pytest
from redis.asyncio import Redis

from picklens.config import get_settings
from picklens.domain import FetchRequest, Intent
from picklens.fetch.factory import build_cascade
from picklens.identity.normalizer import normalize_model
from picklens.registry import get_domain_registry
from picklens.service.container import build_container
from picklens.service.schemas import ProductQuery
from picklens.sites.adapters.rozetka import MAIN_API, api_url

pytestmark = pytest.mark.live


async def test_rozetka_json_api_is_reachable_with_curl_level() -> None:
    settings = get_settings()
    redis = Redis.from_url(settings.redis_url)
    cascade = build_cascade(settings, redis, get_domain_registry())
    try:
        result = await cascade.fetch(FetchRequest(url=api_url(MAIN_API, goodsId="330272713"), max_level=1))
    finally:
        await cascade.close()
        await redis.aclose()
    assert result.ok, result.attempts
    assert "RB38T600FSA" in json.loads(result.body)["data"]["title"]


async def test_searxng_answers_json() -> None:
    settings = get_settings()
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{settings.searxng_url}/search", params={"q": "Samsung RB38T600FSA", "format": "json"}
        )
    assert response.status_code == 200
    assert "results" in response.json()


async def test_full_pipeline_returns_verified_offers() -> None:
    container = build_container(get_settings())
    try:
        answer = await container.products.answer(
            ProductQuery(brand="Samsung", model="RB38T600FSA/UA", intent=Intent.OFFERS, refresh=True)
        )
    finally:
        await container.close()
    model = normalize_model("RB38T600FSA/UA", "Samsung")
    assert answer.product is not None
    assert answer.product.model == model.core
    assert answer.offers
    assert answer.total_cost_usd <= 0.01
