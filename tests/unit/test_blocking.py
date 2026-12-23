import pytest

from pds.fetch.blocking import detect_block, needs_javascript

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
