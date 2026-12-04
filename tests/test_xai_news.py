from datetime import datetime, timezone

import httpx
import pytest

from app.sources import collect, xai_news
from app.sources.xai_news import SourceBlockedError, collect_xai, parse_xai_news, render_with_browser
from tests.conftest import NOW, read_fixture


def test_xai_rendered_page_has_links_and_dates(src_xai):
    items = parse_xai_news(read_fixture("xai_news_rendered.html"), src_xai, NOW)
    assert len(items) >= 5
    assert all(i.company == "xAI" for i in items)
    assert sum(1 for i in items if i.url) >= 1
    assert len({i.url for i in items}) == len(items)
    by_url = {i.url: i for i in items}
    g5 = by_url["https://x.ai/news/grok-5"]
    assert g5.title == "Grok 5 & the road ahead"
    assert g5.published_at == datetime(2026, 11, 20, tzinfo=timezone.utc)
    assert g5.precision == "date"
    assert by_url["https://x.ai/news/grok-voice"].published_at == datetime(2026, 11, 12, tzinfo=timezone.utc)
    assert by_url["https://x.ai/news/colossus-3"].published_at.month == 10
    assert by_url["https://x.ai/news/api-update"].published_at.month == 9
    assert "https://x.ai/news" not in by_url and not any("evil" in i.url for i in items)


def test_xai_undated_item_uses_detected_time(src_xai):
    items = parse_xai_news(read_fixture("xai_news_rendered.html"), src_xai, NOW)
    undated = next(i for i in items if i.url.endswith("/undated-post"))
    assert undated.published_at == NOW and undated.precision == "time"


def test_xai_static_block_page_has_no_items(src_xai):
    assert parse_xai_news(read_fixture("xai_news_static.html"), src_xai, NOW) == []


def _patch(monkeypatch, static, rendered_calls):
    async def fake_fetch(client, url):
        if isinstance(static, Exception):
            raise static
        return static

    async def fake_render(url, timeout_sec):
        rendered_calls.append((url, timeout_sec))
        return read_fixture("xai_news_rendered.html")

    monkeypatch.setattr(xai_news, "fetch_text", fake_fetch)
    monkeypatch.setattr(xai_news, "render_with_browser", fake_render)


async def test_collect_xai_falls_back_to_browser_when_static_has_no_links(src_xai, monkeypatch):
    calls = []
    _patch(monkeypatch, read_fixture("xai_news_static.html"), calls)
    items = await collect_xai(src_xai, None, NOW)
    assert calls and len(items) >= 5


async def test_collect_xai_falls_back_on_http_error(src_xai, monkeypatch):
    calls = []
    req = httpx.Request("GET", src_xai.url)
    err = httpx.HTTPStatusError("403", request=req, response=httpx.Response(403, request=req))
    _patch(monkeypatch, err, calls)
    assert len(await collect_xai(src_xai, None, NOW)) >= 5
    assert len(calls) == 1


async def test_collect_xai_skips_browser_when_static_has_links(src_xai, monkeypatch):
    calls = []
    _patch(monkeypatch, read_fixture("xai_news_rendered.html"), calls)
    assert len(await collect_xai(src_xai, None, NOW)) >= 5
    assert calls == []


async def test_collect_dispatch_uses_xai(src_xai, monkeypatch):
    calls = []
    _patch(monkeypatch, read_fixture("xai_news_rendered.html"), calls)
    assert len(await collect(src_xai, None, NOW)) >= 5


class _FakePage:
    def __init__(self, fail):
        self.fail = fail

    async def goto(self, url, wait_until, timeout):
        assert wait_until == "networkidle" and timeout == 7000
        if self.fail:
            raise RuntimeError("boom")

    async def content(self):
        return "<html>ok</html>"


class _FakeBrowser:
    def __init__(self, fail):
        self.fail, self.closed = fail, False

    async def new_page(self):
        return _FakePage(self.fail)

    async def close(self):
        self.closed = True


def _fake_playwright(browser):
    class _Chromium:
        async def launch(self, **kw):
            assert kw.get("headless") is True
            return browser

    class _PW:
        chromium = _Chromium()

    class _Ctx:
        async def __aenter__(self):
            return _PW()

        async def __aexit__(self, *a):
            return False

    return lambda: _Ctx()


async def test_render_with_browser_returns_content_and_closes(monkeypatch):
    b = _FakeBrowser(fail=False)
    monkeypatch.setattr(xai_news, "async_playwright", _fake_playwright(b))
    assert await render_with_browser("https://x.ai/news", 7) == "<html>ok</html>"
    assert b.closed


async def test_render_with_browser_closes_on_error(monkeypatch):
    b = _FakeBrowser(fail=True)
    monkeypatch.setattr(xai_news, "async_playwright", _fake_playwright(b))
    with pytest.raises(RuntimeError):
        await render_with_browser("https://x.ai/news", 7)
    assert b.closed


async def test_collect_xai_raises_when_browser_also_blocked(src_xai, monkeypatch):
    calls = []
    _patch(monkeypatch, read_fixture("xai_news_static.html"), calls)

    async def blocked(url, timeout_sec):
        return read_fixture("xai_news_static.html")

    monkeypatch.setattr(xai_news, "render_with_browser", blocked)
    with pytest.raises(SourceBlockedError, match="xai"):
        await collect_xai(src_xai, None, NOW)


async def test_collect_xai_empty_but_valid_page_returns_empty(src_xai, monkeypatch):
    _patch(monkeypatch, "<html></html>", [])

    async def empty(url, timeout_sec):
        return "<html><body><h1>News</h1></body></html>"

    monkeypatch.setattr(xai_news, "render_with_browser", empty)
    assert await collect_xai(src_xai, None, NOW) == []
