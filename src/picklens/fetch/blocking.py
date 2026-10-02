import re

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
_MIN_HTML_CHARS = 600
_SMALL_PAGE_CHARS = 40000


def detect_block(status: int, body: str, content_type: str = "") -> str | None:
    head = body[:30000]
    for marker in _STRONG_MARKERS:
        if marker.search(head):
            return f"challenge:{marker.pattern}"
    if status in BLOCK_STATUSES:
        return f"status:{status}"
    if len(body) < _SMALL_PAGE_CHARS:
        for marker in _WEAK_MARKERS:
            if marker.search(head):
                return f"challenge:{marker.pattern}"
    is_html = "html" in content_type.lower() or head.lstrip().lower().startswith(("<!doctype", "<html"))
    if 200 <= status < 300 and is_html and len(body) < _MIN_HTML_CHARS:
        return "empty_html"
    return None
