import asyncio
import os
import socket
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest
import uvicorn

import app.main as main
from app.config import Settings
from app.db import insert_post, list_posts, save_source_status, set_summary
from app.models import RawItem, SourceStatus
from app.pipeline import post_json

pytestmark = pytest.mark.ui
_pw = pytest.importorskip("playwright.sync_api")
sync_playwright, expect = _pw.sync_playwright, _pw.expect

CONFIG = str(Path(__file__).parent.parent / "config.yaml")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _add(ctx, i, company="OpenAI", title=None, minutes=None, precision="time", url=None):
    now = ctx.now()
    item = RawItem(source="openai", company=company, title=title or f"Post {i}",
                   url=url if url is not None else f"https://example.com/{i}",
                   published_at=now - timedelta(minutes=i if minutes is None else minutes),
                   precision=precision, excerpt="")
    pid = insert_post(ctx.conn, item, f"ui{company}{i}", now, "pending", "pending")
    ctx.conn.commit()
    return pid


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("ui")
    s = Settings(_env_file=None, telegram_bot_token="tok", telegram_chat_id=42,
                 db_path=str(tmp / "ui.db"), config_path=CONFIG)
    app = main.create_app(s, start_background=False)
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    holder = {}

    def run():
        loop = asyncio.new_event_loop()
        holder["loop"] = loop
        asyncio.set_event_loop(loop)
        loop.run_until_complete(srv.serve())

    t = threading.Thread(target=run, daemon=True)
    t.start()
    deadline = time.time() + 10
    while not (srv.started and hasattr(app.state, "ctx")):
        assert time.time() < deadline, "server did not start"
        time.sleep(0.05)
    ctx = app.state.ctx
    # 60개: 50 + 10 (페이징 확인용). 오래된 글(OpenAI) + 다른 회사 몇 개.
    ids = [_add(ctx, i) for i in range(2, 62)]
    gid = _add(ctx, 100, company="Google", title="Gemini ships", minutes=1)
    _add(ctx, 101, company="Anthropic", title="Date only", minutes=3, precision="date")
    _add(ctx, 102, company="xAI", title="Unsafe link", minutes=4, url="http://evil.example/x")
    set_summary(ctx.conn, gid, "제미나이 출시", ["첫째 줄 <b>x</b>", "둘째 줄", "셋째 줄"])
    save_source_status(ctx.conn, SourceStatus(
        source="openai", last_run_at=ctx.now(), last_success_at=ctx.now(),
        consecutive_failures=0, last_error=None, last_item_count=1, alerted=False))
    ctx.conn.commit()

    def publish_post_added(company="OpenAI", title="Fresh from SSE"):
        pid = _add(ctx, 900 + int(time.time() * 1000) % 100000, company=company, title=title, minutes=0)
        post = [p for p in list_posts(ctx.conn, limit=5) if p.id == pid][0]
        data = post_json(post, ctx.cfg)
        asyncio.run_coroutine_threadsafe(_publish(app, "post_added", data), holder["loop"]).result(5)
        return pid, data

    def publish_updated(pid):
        post = [p for p in list_posts(ctx.conn, limit=200) if p.id == pid][0]
        data = post_json(post, ctx.cfg)
        asyncio.run_coroutine_threadsafe(_publish(app, "post_updated", data), holder["loop"]).result(5)

    yield {"url": f"http://127.0.0.1:{port}", "ctx": ctx, "ids": ids, "gid": gid,
           "publish": publish_post_added, "update": publish_updated}
    srv.should_exit = True
    t.join(5)


async def _publish(app, event, data):
    app.state.broker.publish(event, data)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
        yield b
        b.close()


@pytest.fixture
def context(browser):
    c = browser.new_context(permissions=["clipboard-read", "clipboard-write"],
                            viewport={"width": 390, "height": 800})
    yield c
    c.close()


@pytest.fixture
def page(context):
    p = context.new_page()
    yield p


def _open(page, server, path="/"):
    page.goto(server["url"] + path)
    page.wait_for_selector("article.post")


def test_dashboard_renders_and_copies(server, page):
    _open(page, server)
    assert page.locator("#company-counts").inner_text().startswith("OpenAI")
    assert page.locator("#m-week").inner_text() != "-"
    assert page.locator("article.post").count() == 50
    first = page.locator("article.post .ask").first
    first.click()
    expect(first).to_have_text("복사됨")
    clip = page.evaluate("navigator.clipboard.readText()")
    assert "원문: https://" in clip  # ask_prompt가 클립보드에 복사됨
    page.wait_for_function("document.querySelector('article.post .ask').textContent !== '복사됨'", timeout=4000)


def test_card_content_and_escaping(server, page):
    _open(page, server)
    card = page.locator(f"#p-{server['gid']}")
    assert "제미나이 출시" in card.inner_text()
    assert "Gemini ships" in card.inner_text()
    assert "첫째 줄 <b>x</b>" in card.inner_text()          # 텍스트로만 표시
    assert card.locator("b").count() == 0
    assert card.locator("a").get_attribute("rel") == "noopener noreferrer"
    assert card.locator("a").get_attribute("target") == "_blank"
    assert "KST" in card.inner_text()
    dateonly = page.locator("article.post", has_text="Date only")
    assert "날짜만 공개" in dateonly.inner_text()
    assert page.locator(f"#p-{server['ids'][0]}").inner_text().count("요약 중…") == 1
    unsafe = page.locator("article.post", has_text="Unsafe link")
    assert unsafe.locator("a").count() == 0
    assert page.locator("text=Claude에서 바로 열기").count() == 0


def test_skipped_post_has_no_pending_summary(server, page):
    ctx = server["ctx"]
    pid = _add(ctx, 777, title="Skipped post", minutes=0)
    ctx.conn.execute("UPDATE posts SET summary_status='skipped' WHERE id=?", (pid,))
    ctx.conn.commit()
    _open(page, server)
    card = page.locator(f"#p-{pid}")
    assert "Skipped post" in card.inner_text()
    assert "요약 중…" not in card.inner_text()
    assert card.locator(".pending").count() == 0


def test_ask_falls_back_to_textarea_when_clipboard_fails(server, page):
    _open(page, server)
    page.evaluate("navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); 0")
    page.locator("article.post .ask").first.click()
    ta = page.locator("article.post textarea.fallback").first
    ta.wait_for()
    assert ta.input_value()


def test_sse_inserts_new_card(server, page):
    _open(page, server)
    n = page.locator("article.post").count()
    pid, _ = server["publish"]()
    page.wait_for_function(f"document.querySelectorAll('article.post').length > {n}")
    assert page.locator("article.post").first.get_attribute("id") == f"p-{pid}"


def test_sse_respects_company_filter_and_updates_in_place(server, page):
    _open(page, server)
    page.locator('#chips [data-company="Google"]').click()
    page.wait_for_function("document.querySelectorAll('article.post').length === 1")
    server["publish"](company="OpenAI", title="Filtered out")
    server["publish"](company="Google", title="Filtered in")
    page.wait_for_selector("article.post:has-text('Filtered in')")
    assert page.locator("article.post:has-text('Filtered out')").count() == 0
    # 필터는 새로고침 후에도 유지
    page.reload()
    page.wait_for_selector("article.post")
    assert page.locator('#chips [data-company="Google"]').get_attribute("aria-pressed") == "true"
    # 업데이트는 제자리 교체
    gid = server["gid"]
    set_summary(server["ctx"].conn, gid, "갱신된 제목", ["a", "b", "c"])
    server["ctx"].conn.commit()
    server["update"](gid)
    page.wait_for_selector(f"#p-{gid}:has-text('갱신된 제목')")
    assert page.locator(f"#p-{gid}").count() == 1


def test_search_filters_and_sse_search_filter(server, page):
    _open(page, server)
    page.fill("#q", "gemini")
    page.wait_for_function("document.querySelectorAll('article.post').length === 1")
    server["publish"](title="Unrelated news")
    server["publish"](title="Another GEMINI thing")
    page.wait_for_selector("article.post:has-text('Another GEMINI thing')")
    assert page.locator("article.post:has-text('Unrelated news')").count() == 0


def test_infinite_scroll_loads_more(server, page):
    _open(page, server)
    before = page.locator("article.post").count()
    assert before == 50
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    page.wait_for_function("document.querySelectorAll('article.post').length > 50")


def test_hash_scrolls_to_card_beyond_first_page(server, page):
    oldest = server["ids"][-1]  # 가장 오래된 글: 첫 페이지 밖
    page.goto(server["url"] + f"/#p-{oldest}")
    page.wait_for_selector(f"#p-{oldest}")
    page.wait_for_function(
        f"(() => {{ const r = document.getElementById('p-{oldest}').getBoundingClientRect();"
        " return r.top >= -1 && r.top < window.innerHeight; })()")


def test_new_badge_uses_last_visit(server, context):
    p1 = context.new_page()
    _open(p1, server)
    # 첫 방문: lastVisit 없음 → 배지 없음
    assert p1.locator(".badge-new").count() == 0
    stored = p1.evaluate("localStorage.getItem('lastVisit')")
    assert stored
    p1.close()
    time.sleep(1.1)
    server["publish"](title="After my visit")
    p2 = context.new_page()
    _open(p2, server)
    badge_card = p2.locator("article.post:has-text('After my visit')")
    assert badge_card.locator(".badge-new").inner_text() == "새 글"
    assert p2.locator("article.post:has-text('Post 5') .badge-new").count() == 0
    p2.close()


def test_status_and_paused_banner(server, page):
    _open(page, server)
    page.wait_for_function("document.querySelectorAll('#status .dot').length > 0")
    assert page.locator("#paused-banner").is_hidden()
    page.route("**/api/status", lambda r: r.fulfill(
        json={"sources": [{"name": "x", "company": "OpenAI", "ok": False, "last_success_at": None}],
              "summary_paused": True}))
    page.reload()
    page.wait_for_selector("#paused-banner:not([hidden])")
    assert page.locator("#paused-banner").inner_text() == "요약이 잠시 멈춰 있어. 제목만 원문으로 보여줄게."
    assert page.locator("#status .dot.bad").count() == 1


def test_no_horizontal_scroll_on_phone(server, browser):
    p = browser.new_page(viewport={"width": 360, "height": 780})
    p.goto(server["url"])
    p.wait_for_selector("article.post")
    assert p.evaluate("document.documentElement.scrollWidth <= 360")
    p.close()


def test_feed_load_failure_shows_retry_without_hammering(server, page):
    calls = {"n": 0, "fail": True}

    def handler(route):
        if "limit=1" in route.request.url or not calls["fail"]:
            return route.continue_()
        calls["n"] += 1
        return route.fulfill(status=500, body="boom")

    page.route("**/api/posts*", handler)
    page.goto(server["url"])
    expect(page.locator("#feed-end")).to_contain_text("불러오기 실패")
    page.wait_for_timeout(2000)
    assert calls["n"] <= 2
    calls["fail"] = False
    page.locator("#feed-end .retry").click()
    page.wait_for_selector("article.post")
    assert page.locator("#feed-end").is_hidden()


def test_load_more_failure_stops_until_retry(server, page):
    _open(page, server)
    calls = {"n": 0, "fail": True}

    def handler(route):
        if "before=" not in route.request.url or not calls["fail"]:
            return route.continue_()
        calls["n"] += 1
        return route.fulfill(status=500, body="boom")

    page.route("**/api/posts*", handler)
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    expect(page.locator("#feed-end")).to_contain_text("불러오기 실패")
    page.wait_for_timeout(2000)
    assert calls["n"] <= 2
    calls["fail"] = False
    page.locator("#feed-end .retry").click()
    page.wait_for_function("document.querySelectorAll('article.post').length > 50")


def test_hash_deeplink_with_failing_api_does_not_freeze(server, page):
    page.route("**/api/posts*", lambda r: r.fulfill(status=500, body="boom"))
    page.goto(server["url"] + "/#p-999999")
    expect(page.locator("#feed-end")).to_contain_text("불러오기 실패")
    assert page.evaluate("1+1") == 2
