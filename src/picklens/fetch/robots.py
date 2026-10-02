import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from redis.asyncio import Redis

from picklens.domain import FetchRequest
from picklens.fetch.base import LevelFetcher, ProxySession

ALLOW_ALL = ""
CACHE_TTL_S = 24 * 3600
ERROR_TTL_S = 600
DISALLOW_ALL_MARKER = "User-agent: *\nDisallow: /\n"


@dataclass(frozen=True)
class Rule:
    allow: bool
    pattern: str
    regex: re.Pattern[str]


def _compile(path: str) -> re.Pattern[str]:
    anchored = path.endswith("$")
    body = re.escape(path[:-1] if anchored else path).replace(r"\*", ".*")
    return re.compile(body + ("$" if anchored else ""))


def parse_rules(text: str, agent: str = "*") -> list[Rule]:
    groups: list[tuple[list[str], list[Rule]]] = []
    agents: list[str] = []
    rules: list[Rule] = []
    reading_agents = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        field, value = (part.strip() for part in line.split(":", 1))
        field = field.lower()
        if field == "user-agent":
            if not reading_agents and (agents or rules):
                groups.append((agents, rules))
                agents, rules = [], []
            agents.append(value.lower())
            reading_agents = True
        elif field in ("allow", "disallow"):
            reading_agents = False
            if value:
                rules.append(Rule(field == "allow", value, _compile(value)))
    if agents or rules:
        groups.append((agents, rules))
    agent = agent.lower()
    specific = [r for names, r in groups if agent != "*" and agent in names]
    selected = specific or [r for names, r in groups if "*" in names]
    return [rule for group in selected for rule in group]


def is_allowed(rules: list[Rule], url: str) -> bool:
    parts = urlsplit(url)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    best: Rule | None = None
    for rule in rules:
        if rule.regex.match(target) and (
            best is None
            or len(rule.pattern) > len(best.pattern)
            or (len(rule.pattern) == len(best.pattern) and rule.allow)
        ):
            best = rule
    return best is None or best.allow


def _is_private(host: str) -> bool:
    if host in ("localhost",) or host.endswith(".local") or "." not in host:
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


class RobotsPolicy:
    def __init__(self, redis: Redis, fetcher: LevelFetcher, timeout_s: float = 15) -> None:
        self._redis = redis
        self._fetcher = fetcher
        self._timeout_s = timeout_s

    async def _robots_text(self, origin: str, host: str) -> str:
        key = f"robots:{host}"
        cached = await self._redis.get(key)
        if cached is not None:
            return cached.decode() if isinstance(cached, bytes) else str(cached)
        result, _ = await self._fetcher.fetch(
            FetchRequest(url=f"{origin}/robots.txt", allow_escalation=False),
            ProxySession("direct"),
            None,
            self._timeout_s,
        )
        if result.error or result.status >= 500:
            text, ttl = DISALLOW_ALL_MARKER, ERROR_TTL_S
        elif 200 <= result.status < 300 and "html" not in result.content_type.lower():
            text, ttl = result.body, CACHE_TTL_S
        else:
            text, ttl = ALLOW_ALL, CACHE_TTL_S
        await self._redis.set(key, text, ex=ttl)
        return text

    async def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if not host or _is_private(host) or parts.path == "/robots.txt":
            return True
        text = await self._robots_text(f"{parts.scheme}://{parts.netloc}", host)
        return is_allowed(parse_rules(text), url)
