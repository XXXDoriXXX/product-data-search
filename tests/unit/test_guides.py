import fakeredis

from picklens.domain import SearchHit
from picklens.extract.markdown import page_markdown
from picklens.fetch.guard import AddressPolicy
from picklens.mocks import FixtureFetchClient, StaticSearchProvider
from picklens.service.guides import GuideService, GuidesRequest, article_text, guide_queries
from picklens.service.pages import PageService
from picklens.sites.registry import get_adapter_registry

ARTICLE = (
    "<!doctype html><html><head><title>Як вибрати офісне крісло: 7 порад</title></head><body>"
    "<nav>Головна | Каталог | Акції</nav>"
    "<h1>Як вибрати офісне крісло</h1>"
    "<p>Спинка з сітки краще вентилюється, ніж екошкіра, і не пітніє влітку під час довгої роботи.</p>"
    "<p>Синхромеханізм гойдання тримає спину під правильним кутом; Tilt дешевший, "
    "але гірше підтримує поперек.</p>"
    "<p>Купити</p>"
    "<h2>Підлокітники</h2><p>Підлокітники 3D і 4D регулюються по висоті, глибині та куту — "
    "це знімає навантаження з плечей.</p>"
    "<footer>© 2026 Shop. Усі права захищені. Підпишіться на розсилку.</footer>"
    "</body></html>"
)


async def resolver(host: str) -> list[str]:
    return ["93.184.216.34"]


def test_queries_cover_choosing_criteria_and_rankings() -> None:
    queries = guide_queries("офісне крісло", 2026)
    assert queries == [
        "як вибрати офісне крісло",
        "офісне крісло на що звернути увагу при виборі",
        "рейтинг офісне крісло 2026",
    ]


def test_article_text_keeps_headings_and_paragraphs_and_drops_page_chrome() -> None:
    text = article_text(page_markdown(ARTICLE), 4000)
    assert "## Підлокітники" in text
    assert "Синхромеханізм гойдання" in text
    assert "Каталог" not in text
    assert "Усі права захищені" not in text
    assert "Купити" not in text


async def test_guides_take_one_article_per_site_and_skip_video_and_marketplaces() -> None:
    hits = [
        SearchHit(
            url="https://blog.example.ua/yak-vybraty-krislo", title="Як вибрати крісло", provider="searxng"
        ),
        SearchHit(url="https://blog.example.ua/inshe", title="Ще стаття", provider="searxng"),
        SearchHit(url="https://www.youtube.com/watch?v=1", title="Відео", provider="searxng"),
        SearchHit(url="https://other.example.ua/porady", title="Поради", provider="searxng"),
    ]
    search = StaticSearchProvider("searxng", lambda q: hits)
    fetch = FixtureFetchClient(
        {"https://blog.example.ua/yak-vybraty-krislo": ARTICLE, "https://other.example.ua/porady": ARTICLE}
    )
    pages = PageService(
        get_adapter_registry(), fetch, fakeredis.FakeAsyncRedis(), policy=AddressPolicy(resolver)
    )
    answer = await GuideService([search], pages).research(GuidesRequest(topic="офісне крісло"))
    assert [g.url for g in answer.guides] == [
        "https://blog.example.ua/yak-vybraty-krislo",
        "https://other.example.ua/porady",
    ]
    assert answer.guides[0].title == "Як вибрати офісне крісло: 7 порад"
    assert "Синхромеханізм" in answer.guides[0].text
    assert len(search.queries) == 3
    assert "untrusted" in answer.note
