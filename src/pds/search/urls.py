import re
from collections.abc import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pds.domain import SearchHit

_TRACKING_PARAMS = re.compile(
    r"^(utm_.*|gclid|gclsrc|dclid|fbclid|yclid|msclkid|srsltid|_openstat|ref|referrer|"
    r"from|source|campaign|mc_cid|mc_eid|gad_source|gbraid|wbraid|cmp|zanpid)$",
    re.I,
)

_LANGUAGE_SEGMENT = re.compile(r"^/(?:ua|uk|ru|en)(?=/)")


def is_web_address(url: str | None) -> bool:
    try:
        parts = urlsplit(url or "")
        return parts.scheme in ("http", "https") and bool(parts.hostname) and parts.port != 0
    except ValueError:
        return False


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    scheme = "https" if parts.scheme in ("http", "https", "") else parts.scheme
    host = (parts.hostname or "").lower().rstrip(".")
    if host.startswith("m.") and "." in host[2:]:
        host = host[2:]
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") + "/"
    query = urlencode(sorted((k, v) for k, v in parse_qsl(parts.query) if not _TRACKING_PARAMS.match(k)))
    return urlunsplit((scheme, host + port, path, query, ""))


def dedupe_key(url: str) -> str:
    canonical = canonical_url(url)
    parts = urlsplit(canonical)
    host = parts.netloc.removeprefix("www.")
    path = _LANGUAGE_SEGMENT.sub("", parts.path)
    return f"{host}{path.rstrip('/')}?{parts.query}"


def dedupe_hits(hits: Iterable[SearchHit]) -> list[SearchHit]:
    seen: dict[str, SearchHit] = {}
    for hit in hits:
        key = dedupe_key(hit.url)
        existing = seen.get(key)
        if existing is None:
            seen[key] = hit.model_copy(update={"url": canonical_url(hit.url)})
        elif not existing.title and hit.title:
            seen[key] = existing.model_copy(
                update={"title": hit.title, "snippet": hit.snippet or existing.snippet}
            )
    return list(seen.values())
