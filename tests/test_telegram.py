import json

import httpx
import pytest
import respx

from app.db import insert_post
from app.models import RawItem
from app.telegram import (
    TelegramClient,
    TelegramError,
    format_burst_message,
    format_kst_short,
    format_post_message,
    handle_update,
    post_keyboard,
    run_bot,
)

API = "https://api.telegram.org/bottok"


def test_format_kst_short(post_factory):
    p = post_factory()
    assert format_kst_short(p.published_at, "time") == "12/2 17:00"
    assert format_kst_short(p.published_at, "date") == "12/2"


def test_format_post_message_with_summary(post_pqc):
    msg = format_post_message(post_pqc)
    assert msg.startswith("<b>[Anthropic]</b> 양자내성암호(PQC) 전환 공동성명\n• 빅테크 8곳 공동 서명")
    assert msg.endswith('12/2 · <a href="https://www.anthropic.com/news/joint-statement-post-quantum-cryptography">원문 보기</a>')
    assert msg.count("\n") == 4


def test_format_post_message_without_summary(post_no_summary):
    msg = format_post_message(post_no_summary)
    lines = msg.split("\n")
    assert lines[0] == f"<b>[Anthropic]</b> {post_no_summary.title}"
    assert lines[1] == "(요약 준비 중)"


@pytest.mark.parametrize("status", ["skipped", "failed"])
def test_format_post_message_without_summary_omits_pending_line(post_factory, status):
    p = post_factory(title_ko=None, summary=None, summary_status=status, precision="date",
                     title="Plain title")
    msg = format_post_message(p)
    assert "요약 준비 중" not in msg
    assert msg.split("\n") == [
        "<b>[Anthropic]</b> Plain title",
        '12/2 · <a href="https://www.anthropic.com/news/x">원문 보기</a>',
    ]


def test_format_post_message_pending_keeps_pending_line(post_factory):
    p = post_factory(title_ko=None, summary=None, summary_status="pending")
    assert "(요약 준비 중)" in format_post_message(p).split("\n")


def test_huge_title_without_summary_still_truncates(post_factory):
    p = post_factory(title="t&" * 5000, title_ko=None, summary=None, summary_status="skipped")
    msg = format_post_message(p)
    assert len(msg) <= 4096 and "요약 준비 중" not in msg


def test_format_escapes_and_truncates(post_factory):
    p = post_factory(title_ko="A & <B>", summary=["x" * 3000, "y" * 3000, "z" * 3000])
    msg = format_post_message(p)
    assert "A &amp; &lt;B&gt;" in msg and len(msg) <= 4096


def test_truncation_never_splits_entity(post_factory):
    p = post_factory(summary=["&" * 3000, "<" * 3000, ">" * 3000])
    msg = format_post_message(p)
    assert len(msg) <= 4096
    import re
    assert not re.search(r"&(?!amp;|lt;|gt;|quot;|#x27;)", msg)
    assert "…" in msg


def test_truncation_shortens_longest_first(post_factory):
    p = post_factory(summary=["a" * 3000, "short", "b" * 2000])
    msg = format_post_message(p)
    assert "• short\n" in msg and len(msg) <= 4096
    assert "a" * 3000 not in msg


def test_huge_title_is_shortened(post_factory):
    p = post_factory(title_ko="t&" * 5000, summary=["a", "b", "c"])
    msg = format_post_message(p)
    assert len(msg) <= 4096 and "<b>[Anthropic]</b>" in msg and msg.count("<b>") == 1


def test_non_https_url_is_not_linked(post_factory):
    assert "<a " not in format_post_message(post_factory(url="javascript:alert(1)"))
    assert "<a " not in format_post_message(post_factory(url=None))
    assert "<a " not in format_post_message(post_factory(url="http://x.com/a"))


def test_url_is_escaped_in_href(post_factory):
    msg = format_post_message(post_factory(url='https://x.com/a?b=1&c="2"'))
    assert 'href="https://x.com/a?b=1&amp;c=&quot;2&quot;"' in msg


def test_keyboard_and_burst():
    assert post_keyboard(5, "https://h") == {
        "inline_keyboard": [[
            {"text": "Claude 질문", "callback_data": "ask:5"},
            {"text": "대시보드", "url": "https://h/#p-5"},
        ]]
    }
    assert format_burst_message("OpenAI", "openai", 9) == (
        "OpenAI(openai) 피드에서 새 글 9건이 한꺼번에 잡혔어. 사이트 개편일 수 있으니 대시보드에서 확인해줘"
    )


# ---- client ----

@pytest.fixture
def sleeps():
    return []


@pytest.fixture
async def tg(sleeps):
    async def fake_sleep(s):
        sleeps.append(s)

    async with httpx.AsyncClient() as http:
        yield TelegramClient("tok", 42, http, sleep=fake_sleep)


@respx.mock
async def test_send_payload_and_message_id(tg):
    route = respx.post(f"{API}/sendMessage").respond(json={"ok": True, "result": {"message_id": 99}})
    kb = post_keyboard(1, "https://h")
    assert await tg.send("hi", kb) == 99
    body = json.loads(route.calls[0].request.content)
    assert body == {"chat_id": 42, "text": "hi", "parse_mode": "HTML",
                    "disable_web_page_preview": True, "reply_markup": kb}


@respx.mock
async def test_send_without_keyboard_has_no_reply_markup(tg):
    route = respx.post(f"{API}/sendMessage").respond(json={"ok": True, "result": {"message_id": 1}})
    await tg.send("hi")
    assert "reply_markup" not in json.loads(route.calls[0].request.content)


@respx.mock
async def test_retries_5xx_then_succeeds(tg, sleeps):
    route = respx.post(f"{API}/sendMessage").mock(side_effect=[
        httpx.Response(502), httpx.ConnectError("boom"),
        httpx.Response(200, json={"ok": True, "result": {"message_id": 3}}),
    ])
    assert await tg.send("hi") == 3
    assert route.call_count == 3 and sleeps == [1, 2]


@respx.mock
async def test_gives_up_after_three_retries(tg, sleeps):
    route = respx.post(f"{API}/sendMessage").respond(500)
    with pytest.raises(TelegramError):
        await tg.send("hi")
    assert route.call_count == 4 and sleeps == [1, 2, 4]


@respx.mock
async def test_429_honors_retry_after_capped(tg, sleeps):
    respx.post(f"{API}/sendMessage").mock(side_effect=[
        httpx.Response(429, json={"ok": False, "description": "slow", "parameters": {"retry_after": 3}}),
        httpx.Response(429, json={"ok": False, "description": "slow", "parameters": {"retry_after": 500}}),
        httpx.Response(200, json={"ok": True, "result": {"message_id": 3}}),
    ])
    assert await tg.send("hi") == 3
    assert sleeps == [3, 30]


@respx.mock
async def test_400_raises_immediately_with_description(tg, sleeps):
    route = respx.post(f"{API}/sendMessage").respond(
        400, json={"ok": False, "description": "Bad Request: can't parse entities"})
    with pytest.raises(TelegramError, match="can't parse entities"):
        await tg.send("hi")
    assert route.call_count == 1 and sleeps == []


@respx.mock
async def test_edit_not_modified_is_success(tg):
    respx.post(f"{API}/editMessageText").respond(
        400, json={"ok": False, "description": "Bad Request: message is not modified: ..."})
    await tg.edit(5, "same")


@respx.mock
async def test_edit_payload(tg):
    route = respx.post(f"{API}/editMessageText").respond(json={"ok": True, "result": True})
    await tg.edit(5, "new", post_keyboard(1, "https://h"))
    body = json.loads(route.calls[0].request.content)
    assert body["message_id"] == 5 and body["parse_mode"] == "HTML" and "reply_markup" in body


@respx.mock
async def test_get_updates_and_answer_callback(tg):
    route = respx.post(f"{API}/getUpdates").respond(json={"ok": True, "result": [{"update_id": 1}]})
    assert await tg.get_updates(10, timeout=5) == [{"update_id": 1}]
    assert json.loads(route.calls[0].request.content) == {"offset": 10, "timeout": 5}
    ans = respx.post(f"{API}/answerCallbackQuery").respond(json={"ok": True, "result": True})
    await tg.answer_callback("cb1")
    assert json.loads(ans.calls[0].request.content) == {"callback_query_id": "cb1"}


# ---- bot ----

class FakeTG:
    chat_id = 42

    def __init__(self):
        self.sent, self.answered = [], []

    async def send(self, text, keyboard=None):
        self.sent.append(text)
        return 1

    async def answer_callback(self, cid):
        self.answered.append(cid)


def _cb(data, chat_id=42, cid="c1"):
    return {"update_id": 5, "callback_query": {
        "id": cid, "data": data, "message": {"chat": {"id": chat_id}}}}


@pytest.fixture
def stored_id(conn, raw_item):
    return insert_post(conn, raw_item, "k1", raw_item.published_at, "pending", "pending")


async def test_bot_answers_only_configured_chat(conn, cfg, stored_id):
    tg = FakeTG()
    await handle_update(tg, conn, cfg, _cb(f"ask:{stored_id}", chat_id=999))
    assert tg.sent == [] and tg.answered == ["c1"]
    await handle_update(tg, conn, cfg, _cb(f"ask:{stored_id}", chat_id=42, cid="c2"))
    assert len(tg.sent) == 1 and tg.sent[0].startswith("<pre>") and tg.sent[0].endswith("</pre>")
    assert "OpenAI이" in tg.sent[0] and tg.answered == ["c1", "c2"]


async def test_bot_continues_when_answer_callback_fails(conn, cfg, stored_id):
    class Stale(FakeTG):
        async def answer_callback(self, cid):
            self.answered.append(cid)
            raise TelegramError("answerCallbackQuery: query is too old")

    tg = Stale()
    await handle_update(tg, conn, cfg, _cb(f"ask:{stored_id}"))
    assert tg.answered == ["c1"]
    assert len(tg.sent) == 1 and tg.sent[0].startswith("<pre>")


async def test_bot_unknown_post_and_garbage(conn, cfg):
    tg = FakeTG()
    await handle_update(tg, conn, cfg, _cb("ask:12345"))
    assert tg.sent == ["글을 찾을 수 없어"]
    await handle_update(tg, conn, cfg, _cb("ask:abc", cid="c2"))
    await handle_update(tg, conn, cfg, _cb("other", cid="c3"))
    await handle_update(tg, conn, cfg, {"update_id": 9, "message": {"text": "hi"}})
    assert tg.sent == ["글을 찾을 수 없어"] and tg.answered == ["c1", "c2", "c3"]


async def test_bot_prompt_escaped_and_fits(conn, cfg, raw_item):
    item = RawItem(**{**raw_item.__dict__, "title": "A & <B> " * 800})
    pid = insert_post(conn, item, "k2", item.published_at, "pending", "pending")
    tg = FakeTG()
    await handle_update(tg, conn, cfg, _cb(f"ask:{pid}"))
    msg = tg.sent[0]
    assert len(msg) <= 4096 and msg.startswith("<pre>") and msg.endswith("</pre>")
    assert "&amp;" in msg and "<B>" not in msg


async def test_run_bot_advances_offset_and_survives_errors(conn, cfg, stored_id, monkeypatch):
    import app.telegram as T

    class Loop(FakeTG):
        def __init__(self):
            super().__init__()
            self.offsets, self.calls = [], 0

        async def get_updates(self, offset, timeout=50):
            self.offsets.append(offset)
            self.calls += 1
            if self.calls == 1:
                raise TelegramError("boom")
            if self.calls == 2:
                return [_cb(f"ask:{stored_id}")]
            raise KeyboardInterrupt  # stop the loop (BaseException)

    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(T.asyncio, "sleep", fake_sleep)
    tg = Loop()
    with pytest.raises(KeyboardInterrupt):
        await run_bot(tg, conn, cfg)
    assert tg.offsets == [0, 0, 6] and slept == [5] and len(tg.sent) == 1
