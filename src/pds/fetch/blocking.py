import re

from lxml import etree
from lxml import html as lxml_html

BLOCK_STATUSES = frozenset({401, 403, 407, 429, 503, 520, 521, 522, 523, 524, 525, 526})


def _compile(*patterns: str) -> list[re.Pattern[str]]:
    return [re.compile(p, re.I) for p in patterns]


_STRONG_MARKERS = _compile(
    r"cf_chl_opt",
    r"cf-browser-verification",
    r"<title>\s*just a moment",
    r"<title>\s*attention required",
    r"<title>\s*access denied",
    r"<title>\s*403 forbidden",
    r"checking your browser before accessing",
    r"request unsuccessful\. incapsula",
    r"geo\.captcha-delivery\.com",
    r"window\._SSR_SKIPPED\s*=\s*true",
    r"<title>\s*hotline\s*</title>",
    r"автоматична перевірка проти небажаних ботів|automatic checking against unwanted bots",
)
_WEAK_MARKERS = _compile(
    r"challenges\.cloudflare\.com",
    r"ddos-guard",
    r"/_Incapsula_Resource",
    r"px-captcha",
    r"g-recaptcha|h-captcha|hcaptcha\.com",
    r"verify you are human",
    r"підтвердіть, що ви не робот|вы не робот",
)
_SCRIPT_CHECK_MARKERS = _compile(
    r"challenge_passed",
    r"awsWafCookieDomainList",
    r"ddos protection",
    r"перевірку вашого браузера|checking your browser",
    r'http-equiv="refresh" content="55"',
)
_JSON_REFUSAL_RE = re.compile(r'\s*\{\s*"url"\s*:\s*"https://geo\.captcha-delivery\.com/')
_UNRELIABLE_TYPES = frozenset({"text/plain", "application/octet-stream"})
_MIN_HTML_CHARS = 600
_SMALL_PAGE_CHARS = 40000
_MAX_CHALLENGE_TEXT_CHARS = 1500
_MAX_SHELL_TEXT_CHARS = 400
_UTF8_PARSER = lxml_html.HTMLParser(encoding="utf-8")
_NOT_TEXT = (etree.Comment, etree.ProcessingInstruction, "script", "style", "noscript", "template")


def is_html(body: str, content_type: str = "") -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in _UNRELIABLE_TYPES:
        return body[:1000].lstrip().lower().startswith("<!doctype html")
    if mime:
        return "html" in mime
    head = body[:1000].lstrip().lower()
    return head.startswith(("<!doctype", "<html")) or "<head" in head or "<body" in head


def visible_text(html: str) -> str:
    try:
        tree = lxml_html.document_fromstring(html.encode("utf-8", "replace"), parser=_UTF8_PARSER)
    except etree.ParserError:
        return ""
    etree.strip_elements(tree, *_NOT_TEXT, with_tail=False)
    return " ".join(" ".join(map(str, tree.itertext())).split())


def needs_javascript(body: str, content_type: str = "") -> bool:
    return (
        is_html(body, content_type)
        and "<script" in body.lower()
        and len(visible_text(body)) < _MAX_SHELL_TEXT_CHARS
    )


def script_check(body: str, content_type: str = "") -> str | None:
    if not needs_javascript(body, content_type):
        return None
    marker = next((m for m in _SCRIPT_CHECK_MARKERS if m.search(body)), None)
    return f"script_check:{marker.pattern}" if marker else None


def detect_block(status: int, body: str, content_type: str = "") -> str | None:
    html = is_html(body, content_type)
    head = body[:30000]
    if html:
        for marker in _STRONG_MARKERS:
            if marker.search(head):
                return f"challenge:{marker.pattern}"
    if status in BLOCK_STATUSES:
        return f"status:{status}"
    if not html:
        return "challenge:json" if _JSON_REFUSAL_RE.match(head) else None
    if len(body) < _SMALL_PAGE_CHARS and len(visible_text(body)) < _MAX_CHALLENGE_TEXT_CHARS:
        for marker in _WEAK_MARKERS:
            if marker.search(head):
                return f"challenge:{marker.pattern}"
    if 200 <= status < 300 and len(body) < _MIN_HTML_CHARS:
        return "empty_html"
    return None
