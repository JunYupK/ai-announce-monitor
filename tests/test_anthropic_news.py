from datetime import datetime, timezone

from app.sources.anthropic_news import parse_anthropic_news
from tests.conftest import read_fixture


def test_anthropic_news_parses_list(src_anthropic):
    items = parse_anthropic_news(read_fixture("anthropic_news.html"), src_anthropic)
    assert len(items) >= 5
    assert all(i.url.startswith("https://www.anthropic.com/") for i in items)
    assert all(i.company == "Anthropic" and i.precision in ("time", "date") for i in items)
    assert len({i.url for i in items}) == len(items)  # 같은 글이 카드 여러 개로 중복되지 않음


def test_anthropic_news_skips_category_links_and_reads_date(src_anthropic):
    items = parse_anthropic_news(read_fixture("anthropic_news.html"), src_anthropic)
    by_url = {i.url: i for i in items}
    assert "https://www.anthropic.com/news/announcements" not in by_url
    assert "https://www.anthropic.com/news/policy" not in by_url
    ipo = by_url["https://www.anthropic.com/news/ipo-close"]
    assert ipo.title.startswith("Anthropic announces closing of initial public offering")
    assert ipo.published_at == datetime(2026, 11, 20, tzinfo=timezone.utc)
    assert ipo.precision == "date"
    assert ipo.excerpt.startswith("Today Anthropic, PBC announced")


def test_anthropic_news_empty_html_returns_empty(src_anthropic):
    assert parse_anthropic_news("<html></html>", src_anthropic) == []


def test_anthropic_news_unparseable_date_skips_item(src_anthropic):
    html = (
        '<div><a href="/news/x"><h3>Title X</h3></a><time>soon</time></div>'
        '<div><a href="/news/y"><h3>Title Y</h3></a><time>Dec 2, 2026</time></div>'
    )
    items = parse_anthropic_news(html, src_anthropic)
    assert [i.url for i in items] == ["https://www.anthropic.com/news/y"]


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
