import asyncio
from datetime import timedelta

import httpx
import pytest

import app.pipeline as pipeline
from app.config import Settings
from app.db import (
    connect, get_meta, get_post, init_schema, insert_post, list_posts, set_summary,
)
from app.events import EventBroker
from app.models import RawItem
from app.pipeline import (
    Context, deliver, post_json, process_pending, run_source, summarize_post,
)
from app.summarizer import SummaryError, SummaryPaused, SummaryResult
from app.telegram import TelegramError
from tests.conftest import NOW

ARTICLE_HTML = (
    "<html><body><article><h1>Big launch</h1>"
    + "".join(f"<p>Paragraph {i} about the new model release and its details.</p>"
              for i in range(20))
    + "</article></body></html>"
)


# ---------- fakes ----------

class Sent:
    def __init__(self, text, keyboard):
        self.text = text
        self.keyboard = keyboard


class FakeTG:
    def __init__(self):
        self.sent: list[Sent] = []
        self.edits: list[tuple[int, str, dict | None]] = []
        self.fail_sends = 0
        self._next_id = 100

    async def send(self, text, keyboard=None):
        if self.fail_sends:
            self.fail_sends -= 1
            raise TelegramError("sendMessage: network error")
        self.sent.append(Sent(text, keyboard))
        self._next_id += 1
        return self._next_id

    async def edit(self, message_id, text, keyboard=None):
        self.edits.append((message_id, text, keyboard))


class FakeSummarizer:
    """outcomes: 순서대로 소비. 'ok' | SummaryError | SummaryPaused 인스턴스. 비면 'ok'."""

    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.calls: list[tuple[str, str]] = []
        self.paused: str | None = None
        self.gate: asyncio.Event | None = None

    def paused_reason(self, now=None):
        return self.paused

    async def summarize(self, title, text, now):
        self.calls.append((title, text))
        if self.gate is not None:
            await self.gate.wait()
        out = self.outcomes.pop(0) if self.outcomes else "ok"
        if isinstance(out, SummaryPaused):
            self.paused = out.reason
            raise out
        if isinstance(out, Exception):
            raise out
        return SummaryResult(f"번역 {title}", ["첫째 줄", "둘째 줄", "셋째 줄"], 10, 5)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def item(n: int, hours_ago: float = 1.0, source="openai", company="OpenAI", url=True,
         excerpt="excerpt text"):
    return RawItem(
        source=source, company=company, title=f"Post {n}",
        url=f"https://openai.com/index/post-{n}" if url else None,
        published_at=NOW - timedelta(hours=hours_ago), precision="time", excerpt=excerpt)


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, telegram_bot_token="tok", telegram_chat_id=42,
                    db_path=str(tmp_path / "m.db"))


def make_ctx(conn, cfg, settings, *, tg=None, summarizer=None, clock=None):
    return Context(conn=conn, cfg=cfg, settings=settings, http=None,
                   summarizer=summarizer or FakeSummarizer(), tg=tg or FakeTG(),
                   broker=EventBroker(), now=clock or Clock(NOW))


@pytest.fixture
def ctx(conn, cfg, settings):
    return make_ctx(conn, cfg, settings)


@pytest.fixture
def feed(monkeypatch):
    """collect를 가짜로 바꾼다. feed.items를 바꾸면 다음 수집 결과가 바뀐다."""

    class Feed:
        items: list = []
        error: Exception | None = None
        calls = 0

    f = Feed()

    async def fake_collect(source, client, now):
        f.calls += 1
        if f.error is not None:
            raise f.error
        return [i for i in f.items if i.source == source.name]

    monkeypatch.setattr(pipeline, "collect", fake_collect)
    return f


@pytest.fixture
def fetched(monkeypatch):
    """원문 fetch를 가짜로. fetched.html=None이면 네트워크 오류."""

    class F:
        html: str | None = ARTICLE_HTML
        urls: list = []

    f = F()

    async def fake_fetch(client, url):
        f.urls.append(url)
        if f.html is None:
            raise httpx.ConnectError("boom")
        return f.html

    monkeypatch.setattr(pipeline, "fetch_text", fake_fetch)
    return f


@pytest.fixture
def fake_collect_items_3(feed):
    feed.items = [item(1, 30), item(2, 20), item(3, 10)]
    return feed


def add_fake_item(feed, n=99, hours_ago=0.0, **kw):
    feed.items = [*feed.items, item(n, hours_ago, **kw)]


def _subscribe(ctx):
    return ctx.broker.subscribe("9.9.9.9")


def _drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


# ---------- run_source ----------

async def test_first_run_stores_without_notifying(ctx, src_openai, fake_collect_items_3, fetched):
    await run_source(ctx, src_openai)
    posts = list_posts(ctx.conn)
    assert ctx.tg.sent == [] and len(posts) == 3
    assert {p.notify_state for p in posts} == {"skipped"}
    # 첫 수집 백필: 최근 10일치는 요약 대기
    assert {p.summary_status for p in posts} == {"pending"}


async def test_first_run_backfill_only_recent_10_days(ctx, src_openai, feed, fetched):
    feed.items = [item(1, 24 * 2), item(2, 24 * 12)]
    await run_source(ctx, src_openai)
    by_title = {p.title: p for p in list_posts(ctx.conn)}
    assert by_title["Post 1"].summary_status == "pending"
    assert by_title["Post 2"].summary_status == "skipped"


async def test_new_item_on_second_run_is_summarized_and_sent(
        ctx, src_openai, fake_collect_items_3, fetched):
    await run_source(ctx, src_openai)              # 첫 실행 3건
    add_fake_item(fake_collect_items_3, hours_ago=0)
    await run_source(ctx, src_openai)
    assert len(ctx.tg.sent) == 1 and "•" in ctx.tg.sent[0].text
    msg = ctx.tg.sent[0]
    assert "번역 Post 99" in msg.text
    new = [p for p in list_posts(ctx.conn) if p.title == "Post 99"][0]
    assert msg.keyboard["inline_keyboard"][0][0]["callback_data"] == f"ask:{new.id}"
    assert new.notify_state == "sent" and new.telegram_message_id == 101
    assert new.notified_at == NOW and new.summary_status == "done"
    # 원문을 가져와 본문을 추출해서 요약에 썼다
    assert fetched.urls == ["https://openai.com/index/post-99"]
    title, text = ctx.summarizer.calls[0]
    assert title == "Post 99" and "Paragraph 3" in text


async def test_same_items_again_are_not_reinserted(ctx, src_openai, fake_collect_items_3, fetched):
    await run_source(ctx, src_openai)
    await run_source(ctx, src_openai)
    assert len(list_posts(ctx.conn)) == 3 and ctx.tg.sent == []


async def test_duplicate_key_within_one_collect_inserted_once(ctx, src_openai, feed, fetched):
    feed.items = [item(1)]
    await run_source(ctx, src_openai)
    feed.items = [item(1), item(2, 0), item(2, 0)]
    await run_source(ctx, src_openai)
    assert len(list_posts(ctx.conn)) == 2 and len(ctx.tg.sent) == 1


async def test_stale_new_item_is_silent(ctx, src_openai, feed, fetched):
    feed.items = [item(1)]
    await run_source(ctx, src_openai)
    add_fake_item(feed, n=2, hours_ago=24 * 5)   # 3일 초과, 10일 이내
    await run_source(ctx, src_openai)
    p = [p for p in list_posts(ctx.conn) if p.title == "Post 2"][0]
    assert ctx.tg.sent == []
    assert p.notify_state == "skipped" and p.summary_status == "pending"


async def test_run_source_publishes_post_added(ctx, src_openai, feed, fetched):
    q = _subscribe(ctx)
    feed.items = [item(1)]
    await run_source(ctx, src_openai)
    events = _drain(q)
    assert [e for e, _ in events] == ["post_added"]
    data = events[0][1]
    assert data["title"] == "Post 1" and data["summary_status"] == "pending"


async def test_burst_sends_one_warning_instead_of_posts(ctx, src_openai, feed, fetched):
    feed.items = [item(0, 50)]
    await run_source(ctx, src_openai)
    feed.items = [item(0, 50)] + [item(n, 0.5) for n in range(1, 10)]   # 새 글 9건 > 8
    await run_source(ctx, src_openai)
    assert len(ctx.tg.sent) == 1
    assert "새 글 9건" in ctx.tg.sent[0].text and ctx.tg.sent[0].keyboard is None
    posts = list_posts(ctx.conn)
    assert len(posts) == 10 and all(p.notify_state == "skipped" for p in posts)


async def test_collect_exception_records_failure_and_alerts_after_threshold(
        ctx, src_xai, feed, fetched):
    feed.error = RuntimeError("blocked <page> & co")
    await run_source(ctx, src_xai)
    assert ctx.tg.sent == []
    await run_source(ctx, src_xai)               # 900초 소스는 2회 연속 실패면 경고
    assert len(ctx.tg.sent) == 1
    text = ctx.tg.sent[0].text
    assert "xAI(xai)" in text and "2회 연속 실패" in text
    assert "RuntimeError: blocked &lt;page&gt; &amp; co" in text   # HTML parse mode용 이스케이프
    assert ctx.tg.sent[0].keyboard is None
    await run_source(ctx, src_xai)
    assert len(ctx.tg.sent) == 1                 # 경고는 한 번만
    # 복구되면 복구 알림 1통
    feed.error = None
    feed.items = [item(1, source="xai", company="xAI")]
    await run_source(ctx, src_xai)
    assert len(ctx.tg.sent) == 2 and "복구" in ctx.tg.sent[1].text


async def test_zero_items_counts_as_failure(ctx, src_xai, feed, fetched):
    feed.items = []
    await run_source(ctx, src_xai)
    await run_source(ctx, src_xai)
    assert len(ctx.tg.sent) == 1 and "파싱 결과 0건" in ctx.tg.sent[0].text


async def test_health_alert_send_failure_does_not_raise(ctx, src_xai, feed, fetched):
    feed.error = RuntimeError("x")
    ctx.tg.fail_sends = 5
    await run_source(ctx, src_xai)
    await run_source(ctx, src_xai)   # 경고 발송이 실패해도 예외 없이 끝난다
    assert ctx.tg.sent == []


# ---------- summarize / deliver ----------

async def test_summary_failure_sends_title_then_edits_later(ctx, src_openai, feed, fetched):
    feed.items = [item(1)]
    await run_source(ctx, src_openai)
    ctx.summarizer.outcomes = [SummaryError("bad json"), SummaryError("bad json again")]
    add_fake_item(feed, n=2, hours_ago=0)
    await run_source(ctx, src_openai)
    # 즉시 1회 재시도까지 실패 → 원제로 먼저 발송, summary_status는 pending 유지
    assert len(ctx.summarizer.calls) == 2
    assert len(ctx.tg.sent) == 1
    sent = ctx.tg.sent[0].text
    assert "Post 2" in sent and "(요약 준비 중)" in sent and "•" not in sent
    p = [p for p in list_posts(ctx.conn) if p.title == "Post 2"][0]
    assert p.summary_status == "pending" and p.summary_attempts == 1
    assert p.notify_state == "sent"
    # process_pending에서 성공 → 같은 메시지를 edit
    q = _subscribe(ctx)
    await process_pending(ctx)
    assert len(ctx.tg.edits) == 1
    mid, text, kb = ctx.tg.edits[0]
    assert mid == p.telegram_message_id
    assert "• 첫째 줄" in text and "번역 Post 2" in text
    assert kb["inline_keyboard"][0][0]["callback_data"] == f"ask:{p.id}"
    assert len(ctx.tg.sent) == 1                  # 새 메시지는 보내지 않음
    assert get_post(ctx.conn, p.id).summary_status == "done"
    updated = [d for e, d in _drain(q) if e == "post_updated"]
    assert any(d["id"] == p.id and d["summary"] == ["첫째 줄", "둘째 줄", "셋째 줄"]
               for d in updated)


async def test_summary_gives_up_after_max_attempts(ctx, src_openai, feed, fetched):
    feed.items = [item(1)]
    await run_source(ctx, src_openai)
    ctx.summarizer.outcomes = [SummaryError("x")] * 100
    add_fake_item(feed, n=2, hours_ago=0)
    await run_source(ctx, src_openai)
    pid = [p for p in list_posts(ctx.conn) if p.title == "Post 2"][0].id
    ctx.summarizer.outcomes = [SummaryError("x")] * 100
    for _ in range(6):
        await process_pending(ctx)
    p = get_post(ctx.conn, pid)
    assert p.summary_status == "failed" and p.summary_attempts == ctx.cfg.summary_max_attempts
    # 실패 후에는 더 시도하지 않는다
    n = len(ctx.summarizer.calls)
    await process_pending(ctx)
    assert len(ctx.summarizer.calls) == n


async def test_summarize_uses_excerpt_and_skips_when_no_text(ctx, conn, fetched):
    fetched.html = None
    pid = insert_post(conn, item(1, excerpt="the excerpt"), "k1", NOW, "pending", "skipped")
    assert await summarize_post(ctx, pid) is True
    assert ctx.summarizer.calls[-1] == ("Post 1", "the excerpt")
    fetched.html = "<html><body></body></html>"   # 본문 추출 결과가 빈 경우
    pid2 = insert_post(conn, item(2, excerpt=""), "k2", NOW, "pending", "skipped")
    # 본문도 발췌도 없으면 제목만으로 Claude를 부르지 않는다
    assert await summarize_post(ctx, pid2) is False
    assert len(ctx.summarizer.calls) == 1
    assert get_post(conn, pid2).summary_status == "skipped"


async def test_challenge_page_without_excerpt_is_skipped_and_sent_title_only(ctx, conn, fetched):
    fetched.html = "<html><head><title>Just a moment...</title></head><body><p>Just a moment...</p></body></html>"
    pid = insert_post(conn, item(1, excerpt=""), "k1", NOW, "pending", "pending")
    await deliver(ctx, pid)
    assert ctx.summarizer.calls == []
    p = get_post(conn, pid)
    assert p.summary_status == "skipped" and p.notify_state == "sent"
    assert len(ctx.tg.sent) == 1 and "Post 1" in ctx.tg.sent[0].text
    await process_pending(ctx)
    assert ctx.summarizer.calls == [] and len(ctx.tg.sent) == 1


async def test_challenge_page_falls_back_to_excerpt(ctx, conn, fetched):
    fetched.html = "<html><head><title>Just a moment...</title></head><body><p>Just a moment...</p></body></html>"
    pid = insert_post(conn, item(1, excerpt="real excerpt"), "k1", NOW, "pending", "skipped")
    assert await summarize_post(ctx, pid) is True
    assert ctx.summarizer.calls == [("Post 1", "real excerpt")]


async def test_summary_completing_during_send_edits_message(ctx, conn, fetched):
    pid = insert_post(conn, item(1), "k1", NOW, "pending", "pending")

    async def racing_send(text, keyboard=None):
        ctx.tg.sent.append(Sent(text, keyboard))
        set_summary(conn, pid, "번역", ["a", "b", "c"])   # 발송 중에 요약이 끝난다
        return 777

    ctx.summarizer.outcomes = [SummaryError("x"), SummaryError("x")]   # 요약 실패 → 원제로 발송
    ctx.tg.send = racing_send
    await deliver(ctx, pid)
    assert "(요약 준비 중)" in ctx.tg.sent[0].text
    assert len(ctx.tg.edits) == 1
    mid, text, kb = ctx.tg.edits[0]
    assert mid == 777 and "• a" in text and kb is not None


async def test_race_edit_failure_is_swallowed(ctx, conn, fetched):
    pid = insert_post(conn, item(1), "k1", NOW, "pending", "pending")

    async def racing_send(text, keyboard=None):
        set_summary(conn, pid, "번역", ["a", "b", "c"])
        return 5

    async def bad_edit(*a, **k):
        raise TelegramError("nope")

    ctx.summarizer.outcomes = [SummaryError("x"), SummaryError("x")]
    ctx.tg.send, ctx.tg.edit = racing_send, bad_edit
    await deliver(ctx, pid)
    assert get_post(conn, pid).notify_state == "sent"


async def test_summarize_does_not_fetch_non_https(ctx, conn, fetched):
    it = RawItem("openai", "OpenAI", "T", "http://openai.com/x", NOW, "time", "ex")
    pid = insert_post(conn, it, "k", NOW, "pending", "skipped")
    pid2 = insert_post(conn, item(2, url=False), "k2", NOW, "pending", "skipped")
    await summarize_post(ctx, pid)
    await summarize_post(ctx, pid2)
    assert fetched.urls == []
    assert ctx.summarizer.calls[0] == ("T", "ex")


async def test_summarize_post_skips_non_pending(ctx, conn, fetched):
    pid = insert_post(conn, item(1), "k", NOW, "done", "skipped")
    assert await summarize_post(ctx, pid) is False
    assert ctx.summarizer.calls == []


async def test_paused_summary_alerts_once(ctx, src_openai, feed, fetched):
    feed.items = [item(1)]
    await run_source(ctx, src_openai)
    ctx.summarizer.outcomes = [SummaryPaused("budget")]
    feed.items = [item(1), item(2, 0), item(3, 0)]
    await run_source(ctx, src_openai)
    texts = [s.text for s in ctx.tg.sent]
    assert texts.count("요약 중단됨: 월 예산 초과") == 1
    post_msgs = [t for t in texts if t.startswith("<b>[OpenAI]</b>")]
    assert len(post_msgs) == 2 and all("(요약 준비 중)" in t for t in post_msgs)
    # 일시정지는 attempts를 올리지 않는다
    for p in list_posts(ctx.conn):
        if p.title in ("Post 2", "Post 3"):
            assert p.summary_status == "pending" and p.summary_attempts == 0
    assert get_meta(ctx.conn, "summary_paused_alerted") == "budget"
    # 일시정지 중 process_pending은 요약을 시도하지도, 다시 알리지도 않는다
    n = len(ctx.summarizer.calls)
    await process_pending(ctx)
    assert len(ctx.summarizer.calls) == n and len(ctx.tg.sent) == 3


async def test_pause_alert_rearms_after_resume(ctx, conn, fetched):
    ctx.summarizer.paused = "credit"
    await process_pending(ctx)
    await process_pending(ctx)
    assert [s.text for s in ctx.tg.sent] == ["요약 중단됨: API 크레딧 부족"]
    ctx.summarizer.paused = None
    pid = insert_post(conn, item(1), "k", NOW, "pending", "skipped")
    await process_pending(ctx)
    assert get_post(conn, pid).summary_status == "done"
    assert get_meta(conn, "summary_paused_alerted") is None
    ctx.summarizer.paused = "budget"
    await process_pending(ctx)
    assert ctx.tg.sent[-1].text == "요약 중단됨: 월 예산 초과" and len(ctx.tg.sent) == 2


async def test_pause_alert_retried_when_send_fails(ctx, fetched):
    ctx.summarizer.paused = "budget"
    ctx.tg.fail_sends = 1
    await process_pending(ctx)
    assert ctx.tg.sent == [] and get_meta(ctx.conn, "summary_paused_alerted") is None
    await process_pending(ctx)
    assert [s.text for s in ctx.tg.sent] == ["요약 중단됨: 월 예산 초과"]


async def test_deliver_is_noop_when_already_sent(ctx, conn, fetched):
    pid = insert_post(conn, item(1), "k", NOW, "pending", "pending")
    await deliver(ctx, pid)
    await deliver(ctx, pid)
    assert len(ctx.tg.sent) == 1


async def test_deliver_noop_for_skipped_or_missing(ctx, conn, fetched):
    pid = insert_post(conn, item(1), "k", NOW, "pending", "skipped")
    await deliver(ctx, pid)
    await deliver(ctx, 12345)
    assert ctx.tg.sent == [] and ctx.summarizer.calls == []


async def test_telegram_failure_leaves_pending_and_retries(ctx, src_openai, feed, fetched):
    feed.items = [item(1)]
    await run_source(ctx, src_openai)
    ctx.tg.fail_sends = 1
    add_fake_item(feed, n=2, hours_ago=0)
    await run_source(ctx, src_openai)            # 예외 없이 끝나야 함
    p = [p for p in list_posts(ctx.conn) if p.title == "Post 2"][0]
    assert ctx.tg.sent == [] and p.notify_state == "pending"
    await process_pending(ctx)
    assert len(ctx.tg.sent) == 1 and get_post(ctx.conn, p.id).notify_state == "sent"
    await process_pending(ctx)
    assert len(ctx.tg.sent) == 1


async def test_pending_notify_older_than_24h_not_retried(ctx, conn, fetched):
    insert_post(conn, item(1), "k", NOW - timedelta(hours=25), "done", "pending")
    await process_pending(ctx)
    assert ctx.tg.sent == []


async def test_restart_between_insert_and_notify_sends_once(
        cfg, settings, src_openai, feed, fetched, monkeypatch, tmp_path):
    path = str(tmp_path / "restart.db")
    c1 = connect(path)
    init_schema(c1)
    ctx1 = make_ctx(c1, cfg, settings)
    feed.items = [item(1)]
    await run_source(ctx1, src_openai)

    class Crash(Exception):
        pass

    async def crash(ctx, post_id):
        raise Crash()

    feed.items = [item(1), item(2, 0)]
    with monkeypatch.context() as m:
        m.setattr(pipeline, "deliver", crash)   # 저장 직후, 발송 전에 프로세스가 죽는다
        with pytest.raises(Crash):
            await run_source(ctx1, src_openai)
    c1.close()

    c2 = connect(path)                          # 재시작: 같은 DB, 새 컨텍스트
    ctx2 = make_ctx(c2, cfg, settings, clock=Clock(NOW + timedelta(minutes=5)))
    await process_pending(ctx2)
    await process_pending(ctx2)
    await run_source(ctx2, src_openai)          # 같은 글이 다시 수집돼도 새 글이 아님
    total_sent = len(ctx1.tg.sent) + len(ctx2.tg.sent)
    assert total_sent == 1
    assert "Post 2" in ctx2.tg.sent[0].text
    c2.close()


async def test_concurrent_deliver_sends_once(ctx, conn, fetched):
    pid = insert_post(conn, item(1), "k", NOW, "pending", "pending")
    ctx.summarizer.gate = asyncio.Event()
    t1 = asyncio.create_task(deliver(ctx, pid))
    await asyncio.sleep(0)
    t2 = asyncio.create_task(process_pending(ctx))
    await asyncio.sleep(0)
    ctx.summarizer.gate.set()
    await asyncio.gather(t1, t2)
    assert len(ctx.tg.sent) == 1
    assert len(ctx.summarizer.calls) == 1


# ---------- post_json ----------

def test_post_json(cfg, post_pqc, post_factory):
    d = post_json(post_pqc, cfg)
    assert set(d) == {"id", "company", "source", "title", "title_ko", "summary", "url",
                      "published_at", "precision", "detected_at", "summary_status",
                      "ask_prompt"}
    assert d["id"] == 7 and d["company"] == "Anthropic" and d["source"] == "anthropic"
    assert d["url"] == post_pqc.url
    assert d["published_at"] == "2026-12-02T00:00:00+00:00"
    assert d["detected_at"] == NOW.isoformat()
    assert d["precision"] == "date" and d["summary_status"] == "done"
    assert d["summary"] == post_pqc.summary
    assert "양자내성암호(PQC) 전환 공동성명" in d["ask_prompt"]
    assert post_json(post_factory(url="http://x.com/a"), cfg)["url"] is None
    assert post_json(post_factory(url=None), cfg)["url"] is None



async def test_process_pending_summarizes_unsent_post_once_per_cycle(ctx, conn, fetched):
    # 발송 대기 + 요약 대기인 글: deliver에서 요약을 시도했으면 같은 주기에 또 시도하지 않는다
    pid = insert_post(conn, item(1), "k", NOW, "pending", "pending")
    ctx.summarizer.outcomes = [SummaryError("x")] * 10
    ctx.tg.fail_sends = 1
    await process_pending(ctx)
    p = get_post(conn, pid)
    assert len(ctx.summarizer.calls) == 2      # 1회 + 즉시 재시도 1회
    assert p.summary_attempts == 1 and p.notify_state == "pending"
