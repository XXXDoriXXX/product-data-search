import json
from pathlib import Path

import pytest

from picklens.domain import Intent
from picklens.identity.normalizer import normalize_model
from picklens.search.providers import parse_brave, parse_searxng, parse_serper
from picklens.search.queries import build_queries
from picklens.search.sitemap_crawler import parse_sitemap, parse_yml_feed, url_model_token
from picklens.search.urls import canonical_url, dedupe_hits, dedupe_key


def load(fixtures_dir: Path, name: str) -> dict[str, object]:
    data: dict[str, object] = json.loads((fixtures_dir / "search" / name).read_text("utf-8"))
    return data


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "http://bt.rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p330272713/?utm_source=google&gclid=1#reviews",
            "https://bt.rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p330272713/",
        ),
        ("https://m.rozetka.com.ua/x/?b=2&a=1", "https://rozetka.com.ua/x/?a=1&b=2"),
        ("https://Comfy.UA//ua//x.html", "https://comfy.ua/ua/x.html"),
    ],
)
def test_canonical_url_strips_tracking_and_normalizes(url: str, expected: str) -> None:
    assert canonical_url(url) == expected


def test_dedupe_treats_www_and_trailing_slash_as_same_page() -> None:
    assert dedupe_key("https://www.hotline.ua/x/") == dedupe_key("https://hotline.ua/x")
    assert dedupe_key("https://epicentrk.ua/ua/shop/beko-rcna.html") == dedupe_key(
        "https://epicentrk.ua/shop/beko-rcna.html"
    )
    assert dedupe_key("https://allo.ua/ru/holodilniki/x.html") == dedupe_key(
        "https://allo.ua/ua/holodilniki/x.html"
    )
    assert dedupe_key("https://shop.ua/uakit/x") != dedupe_key("https://shop.ua/x")


def test_parse_searxng_recorded_response(fixtures_dir: Path) -> None:
    hits = parse_searxng(load(fixtures_dir, "searxng_samsung_rb38t600fsa.json"))
    assert len(hits) > 10
    assert hits[0].provider == "searxng"
    assert any("rozetka.com.ua" in h.url for h in hits)
    deduped = dedupe_hits(hits)
    assert len(deduped) <= len(hits)


def test_parse_serper_schema_sample_includes_shopping_prices(fixtures_dir: Path) -> None:
    hits = parse_serper(load(fixtures_dir, "serper_schema_sample.json"))
    assert [h.rank for h in hits[:3]] == [1, 2, 3]
    shopping = hits[-1]
    assert shopping.price is not None
    assert str(shopping.price) == "25999.00"


def test_parse_brave_strips_markup(fixtures_dir: Path) -> None:
    hits = parse_brave(load(fixtures_dir, "brave_schema_sample.json"))
    assert hits[0].snippet == "Купити Samsung RB38T600FSA/UA"


def test_build_queries_are_unique_and_bounded() -> None:
    model = normalize_model("RB38T600FSA/UA", "Samsung")
    queries = build_queries(model, Intent.SPECS)
    assert queries[0] == 'Samsung "RB38T600FSA"'
    assert "Samsung RB38T600FSA/UA характеристики" in queries
    assert len(queries) == len(set(queries)) <= 4


def test_exact_phrase_keeps_the_separators_shops_write() -> None:
    queries = build_queries(normalize_model("B-710", "GT Racer"), Intent.OFFERS)
    assert queries[0] == 'GT Racer "B-710"'
    assert queries[1] == "GT Racer B-710 ціна купити"


def test_parse_sitemap_index_and_urlset() -> None:
    index = b"""<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://shop.ua/sitemap-products-1.xml</loc></sitemap></sitemapindex>"""
    children, urls = parse_sitemap(index)
    assert children == ["https://shop.ua/sitemap-products-1.xml"]
    assert urls == []
    urlset = b"""<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://shop.ua/samsung-rb38t600fsa-ua/</loc><lastmod>2026-09-01</lastmod></url></urlset>"""
    _, urls = parse_sitemap(urlset)
    assert urls[0].url == "https://shop.ua/samsung-rb38t600fsa-ua/"
    assert urls[0].lastmod is not None


def test_url_model_token_contains_compact_model() -> None:
    token = url_model_token("https://bt.rozetka.com.ua/ua/samsung_rb38t600fsa_ua/p330272713/")
    assert "RB38T600FSA" in token


def test_parse_yml_feed_extracts_offer_fields() -> None:
    feed = """<?xml version="1.0" encoding="UTF-8"?><yml_catalog><shop><offers>
      <offer id="1" available="true"><url>https://shop.ua/p1</url><price>25999</price>
      <currencyId>UAH</currencyId><vendor>Samsung</vendor><model>RB38T600FSA/UA</model>
      <barcode>8806090962172</barcode><param name="Об'єм">385 л</param></offer>
    </offers></shop></yml_catalog>""".encode()
    offers = parse_yml_feed(feed)
    assert offers[0].payload["price"] == "25999"
    assert offers[0].payload["barcodes"] == ["8806090962172"]
    assert "RB38T600FSA" in offers[0].model_token


def test_empty_sitemap_and_feed_bodies_are_tolerated() -> None:
    assert parse_sitemap(b"") == ([], [])
    assert parse_sitemap(b"   \n") == ([], [])
    assert parse_yml_feed(b"") == []
