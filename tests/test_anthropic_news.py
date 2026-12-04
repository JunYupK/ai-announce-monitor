from datetime import datetime, timezone

from app.sources.anthropic_news import parse_anthropic_news
from tests.conftest import NOW, read_fixture


def test_anthropic_news_parses_list(src_anthropic):
    items = parse_anthropic_news(read_fixture("anthropic_news.html"), src_anthropic, NOW)
    assert len(items) >= 5
    assert all(i.url.startswith("https://www.anthropic.com/") for i in items)
    assert all(i.company == "Anthropic" and i.precision in ("time", "date") for i in items)
    assert len({i.url for i in items}) == len(items)  # 같은 글이 카드 여러 개로 중복되지 않음


def test_anthropic_news_skips_category_links_and_reads_date(src_anthropic):
    items = parse_anthropic_news(read_fixture("anthropic_news.html"), src_anthropic, NOW)
    by_url = {i.url: i for i in items}
    assert "https://www.anthropic.com/news/announcements" not in by_url
    assert "https://www.anthropic.com/news/policy" not in by_url
    ipo = by_url["https://www.anthropic.com/news/ipo-close"]
    assert ipo.title.startswith("Anthropic announces closing of initial public offering")
    assert ipo.published_at == datetime(2026, 11, 20, tzinfo=timezone.utc)
    assert ipo.precision == "date"
    assert ipo.excerpt.startswith("Today Anthropic, PBC announced")


def test_anthropic_news_empty_html_returns_empty(src_anthropic):
    assert parse_anthropic_news("<html></html>", src_anthropic, NOW) == []


def test_anthropic_news_unparseable_date_uses_detected_time(src_anthropic):
    html = (
        '<div><a href="/news/x"><h3>Title X</h3></a><time>soon</time></div>'
        '<div><a href="/news/y"><h3>Title Y</h3></a></div>'
        '<div><a href="/news/z"><h3>Title Z</h3></a><time>Dec 2, 2026</time></div>'
    )
    items = {i.url.rsplit("/", 1)[1]: i for i in parse_anthropic_news(html, src_anthropic, NOW)}
    assert set(items) == {"x", "y", "z"}
    for k in ("x", "y"):
        assert items[k].published_at == NOW and items[k].precision == "time"
    assert items["z"].published_at == datetime(2026, 12, 2, tzinfo=timezone.utc)
    assert items["z"].precision == "date"


def test_anthropic_news_container_with_several_cards(src_anthropic):
    html = (
        "<section>"
        '<a href="/news/a"><h3>A</h3><time>Dec 1, 2026</time></a>'
        '<div><a href="/news/b"><h3>B</h3></a><time>Nov 30, 2026</time></div>'
        "</section>"
    )
    items = {i.url.rsplit("/", 1)[1]: i for i in parse_anthropic_news(html, src_anthropic, NOW)}
    assert items["a"].published_at == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert items["b"].published_at == datetime(2026, 11, 30, tzinfo=timezone.utc)
    assert items["a"].precision == items["b"].precision == "date"


async def test_collect_dispatches_anthropic_with_single_request(src_anthropic):
    import httpx

    from app.sources import collect
    from tests.conftest import NOW

    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, text=read_fixture("anthropic_news.html"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await collect(src_anthropic, client, NOW)
    assert len(items) >= 5
    assert calls == ["https://www.anthropic.com/news"]
