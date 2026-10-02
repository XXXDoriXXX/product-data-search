from datetime import UTC, datetime

import fakeredis
import pytest

from picklens.domain import FetchRequest, FetchResult
from picklens.fetch.base import HarvestedCookies, ProxySession
from picklens.fetch.robots import RobotsPolicy, is_allowed, parse_rules

ROZETKA_LIKE = """User-Agent: *
Disallow: /cgi-bin
Disallow: */search/
Disallow: /*utm_medium=rooms*
Allow: /ua/search/allowed$

User-agent: ClaudeBot
Allow: /
"""


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p330272713/", True),
        ("https://rozetka.com.ua/ua/search/?text=x", False),
        ("https://rozetka.com.ua/search/", False),
        ("https://rozetka.com.ua/ua/search/allowed", True),
        ("https://rozetka.com.ua/ua/search/allowed/more", False),
        ("https://rozetka.com.ua/p/?utm_medium=rooms_x", False),
        ("https://rozetka.com.ua/cgi-bin/x", False),
    ],
)
def test_wildcard_and_longest_match_rules(url: str, allowed: bool) -> None:
    assert is_allowed(parse_rules(ROZETKA_LIKE), url) is allowed


def test_named_agent_group_is_ignored_for_star_agent() -> None:
    rules = parse_rules(ROZETKA_LIKE, agent="*")
    assert not is_allowed(rules, "https://x.ua/a/search/")
    assert is_allowed(parse_rules(ROZETKA_LIKE, agent="claudebot"), "https://x.ua/a/search/")


def test_empty_rules_allow_everything() -> None:
    assert is_allowed(parse_rules(""), "https://x.ua/anything")


class RobotsFetcher:
    level = 1
    name = "robots"

    def __init__(self, status: int, body: str, content_type: str = "text/plain") -> None:
        self.status, self.body, self.content_type = status, body, content_type
        self.calls = 0

    async def fetch(
        self, request: FetchRequest, proxy: ProxySession, cookies: HarvestedCookies | None, timeout_s: float
    ) -> tuple[FetchResult, HarvestedCookies | None]:
        self.calls += 1
        return (
            FetchResult(
                url=request.url,
                final_url=request.url,
                status=self.status,
                body=self.body,
                content_type=self.content_type,
                level=1,
                fetched_at=datetime.now(UTC),
            ),
            None,
        )


async def test_policy_caches_robots_and_skips_private_hosts() -> None:
    fetcher = RobotsFetcher(200, ROZETKA_LIKE)
    policy = RobotsPolicy(fakeredis.FakeAsyncRedis(), fetcher)
    assert await policy.allowed("https://comfy.ua/ua/p.html")
    assert not await policy.allowed("https://comfy.ua/ua/search/?q=x")
    assert fetcher.calls == 1
    assert await policy.allowed("http://localhost:58888/search?q=x")
    assert await policy.allowed("http://searxng:8080/search?q=x")


async def test_missing_robots_allows_and_server_error_disallows() -> None:
    assert await RobotsPolicy(fakeredis.FakeAsyncRedis(), RobotsFetcher(404, "")).allowed("https://a.ua/x")
    assert await RobotsPolicy(fakeredis.FakeAsyncRedis(), RobotsFetcher(200, "<html>", "text/html")).allowed(
        "https://a.ua/x"
    )
    assert not await RobotsPolicy(fakeredis.FakeAsyncRedis(), RobotsFetcher(503, "")).allowed(
        "https://a.ua/x"
    )
