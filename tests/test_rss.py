from datetime import datetime, timezone

import httpx
import pytest
import respx

from app.sources import collect
from app.sources.http import USER_AGENT, fetch_text, make_client
from app.sources.rss import FeedParseError, parse_rss
from tests.conftest import NOW, read_fixture


def test_parse_real_feeds_yield_items(src_openai, src_gemini, src_deepmind):
    for src, f in [
        (src_openai, "openai_rss.xml"),
        (src_gemini, "gemini_rss.xml"),
        (src_deepmind, "deepmind_rss.xml"),
    ]:
        items = parse_rss(read_fixture(f), src, NOW)
        assert len(items) >= 5
        assert all(i.url and i.url.startswith("https://") for i in items)
        assert all(i.published_at.tzinfo is not None and i.precision == "time" for i in items)
        assert all(i.company == src.company and i.source == src.name for i in items)


def test_rss_parses_pubdate_to_utc(src_openai):
    items = parse_rss(read_fixture("minimal_rss.xml"), src_openai, NOW)
    assert items[0].published_at == datetime(2026, 12, 2, 8, 0, tzinfo=timezone.utc)
    assert items[0].title == "A & B"


def test_rss_missing_date_uses_detected_time(src_openai):
    items = parse_rss(read_fixture("minimal_rss.xml"), src_openai, NOW)
    assert items[1].published_at == NOW and items[1].precision == "time"


def test_rss_excerpt_strips_html_and_truncates(src_openai):
    items = parse_rss(read_fixture("minimal_rss.xml"), src_openai, NOW)
    assert items[0].excerpt == "Hello world"
    xml = (
        '<rss version="2.0"><channel><item><title>T</title><link>https://x.com/1</link>'
        f"<description>{'a' * 900}</description></item></channel></rss>"
    )
    assert len(parse_rss(xml, src_openai, NOW)[0].excerpt) == 500


@respx.mock
async def test_fetch_text_sends_ua_and_follows_redirect():
    respx.get("https://a.test/old").mock(
        return_value=httpx.Response(301, headers={"location": "https://a.test/new"})
    )
    route = respx.get("https://a.test/new").mock(return_value=httpx.Response(200, text="ok"))
    async with make_client(20) as client:
        assert await fetch_text(client, "https://a.test/old") == "ok"
    assert route.calls[0].request.headers["user-agent"] == USER_AGENT


@respx.mock
async def test_fetch_text_raises_on_http_error():
    respx.get("https://a.test/x").mock(return_value=httpx.Response(403))
    async with make_client(20) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await fetch_text(client, "https://a.test/x")


@respx.mock
async def test_collect_dispatches_rss_and_rejects_unimplemented(src_openai):
    respx.get(src_openai.url).mock(
        return_value=httpx.Response(200, text=read_fixture("minimal_rss.xml"))
    )
    async with make_client(20) as client:
        assert len(await collect(src_openai, client, NOW)) == 2
        src_openai.kind = "bogus"
        with pytest.raises(NotImplementedError):
            await collect(src_openai, client, NOW)


def test_parse_rss_raises_on_non_feed_body(src_openai):
    html = "<html><head><title>Just a moment...</title></head><body>challenge</body></html>"
    with pytest.raises(FeedParseError):
        parse_rss(html, src_openai, NOW)
    with pytest.raises(FeedParseError):
        parse_rss('<rss version="2.0"><channel><title>x', src_openai, NOW)


def test_parse_rss_valid_empty_feed_returns_empty(src_openai):
    xml = '<rss version="2.0"><channel><title>x</title></channel></rss>'
    assert parse_rss(xml, src_openai, NOW) == []
