import time

import pytest

from pds.fetch.blocking import detect_block, is_html, needs_javascript, visible_text

HOTLINE_CHECK = (
    "<!doctype html><html><head><title>Hotline</title><script>" + "var a=1;" * 200 + "</script></head><body>"
    "<p>Автоматична перевірка проти небажаних ботів...</p>"
    "<p>Automatic checking against unwanted bots…</p></body></html>"
)
ARTICLE = "<p>" + "Нові сервіси еквайрингу для магазинів. " * 60 + "</p>"
CONTACT_FORM = '<form><div class="g-recaptcha"></div><button>Надіслати</button></form>'
SCRIPTED_PAGE = (
    "<!doctype html><html><body><div id=app></div><script>" + "x();" * 5000 + "</script></body></html>"
)


def test_hotline_bot_check_with_status_200_is_a_block() -> None:
    assert detect_block(200, HOTLINE_CHECK, "text/html") is not None


def test_an_article_with_a_protected_contact_form_is_a_normal_page() -> None:
    assert detect_block(200, f"<html><body>{ARTICLE}{CONTACT_FORM}</body></html>", "text/html") is None


def test_a_page_that_is_only_a_captcha_is_a_block() -> None:
    body = f"<html><head><script>{'x();' * 500}</script></head><body>{CONTACT_FORM}</body></html>"
    assert detect_block(200, body, "text/html") is not None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (SCRIPTED_PAGE, True),
        (f"<html><body>{ARTICLE}<script>x()</script></body></html>", False),
        ("{}", False),
    ],
)
def test_needs_javascript(body: str, expected: bool) -> None:
    assert needs_javascript(body) is expected


@pytest.mark.parametrize("piece", ["<script", "<script>", "<!--", "<", "<template><p>"])
def test_a_hostile_page_is_read_in_linear_time(piece: str) -> None:
    started = time.monotonic()
    visible_text("<html><body>" + piece * (1_000_000 // len(piece)))
    assert time.monotonic() - started < 2


def test_visible_text_leaves_out_code_and_comments() -> None:
    page = "<html><body><p>Ціна</p><script>x()</script>999<!-- note --><style>p{}</style> грн</body></html>"
    assert visible_text(page) == "Ціна 999 грн"


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/plain; charset=utf-8", "if 'cf_chl_opt' in html: raise Blocked()"),
        ("application/json", '{"note": "g-recaptcha and verify you are human"}'),
        ("application/xml", "<doc><title>Just a moment</title></doc>"),
        ("text/plain; charset=utf-8", "<html><head><title>Just a moment</title></head></html>"),
    ],
)
def test_non_html_documents_with_challenge_words_are_not_blocks(content_type: str, body: str) -> None:
    assert detect_block(200, body, content_type) is None
    assert detect_block(403, body, content_type) == "status:403"


@pytest.mark.parametrize("content_type", ["text/plain", "application/octet-stream"])
def test_a_whole_html_page_with_a_wrong_type_is_read_as_html(content_type: str) -> None:
    check = "<!DOCTYPE html><html><head><title>Just a moment...</title></head></html>"
    assert detect_block(200, check, content_type) is not None
    assert is_html("\n<!doctype html><html><body>Товар</body></html>", content_type)
    assert not is_html("Приклад: <!doctype html>", content_type)


def test_a_refusal_answered_as_json_is_a_block() -> None:
    body = '{"url":"https://geo.captcha-delivery.com/captcha/?initialCid=1"}'
    assert detect_block(200, body, "application/json") is not None
    assert detect_block(200, '{"text": "about geo.captcha-delivery.com"}', "application/json") is None
