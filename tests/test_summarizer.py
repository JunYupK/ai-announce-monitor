import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app.config import AppConfig
from app.db import add_usage, get_meta, month_cost, set_meta
from app.summarizer import (
    SYSTEM_PROMPT,
    Summarizer,
    SummaryError,
    SummaryPaused,
    estimate_cost,
    extract_article_text,
    parse_summary_json,
)
from tests.conftest import NOW

OK_TEXT = json.dumps({"title_ko": "제목", "summary": ["a", "b", "c"]}, ensure_ascii=False)


@pytest.fixture
def cfg():
    return AppConfig(sources=[], ask_prompt="x")


class FakeClient:
    def __init__(self, text=OK_TEXT, in_tok=100, out_tok=50, stop_reason="end_turn", exc=None):
        self.calls = []
        self._resp = SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=in_tok, output_tokens=out_tok),
            stop_reason=stop_reason,
        )
        self._exc = exc
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kw):
        self.calls.append(kw)
        if self._exc:
            raise self._exc
        return self._resp


def _resp(status):
    return httpx2.Response(
        status, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))


def status_exc(cls, status, msg):
    return cls(msg, response=_resp(status), body=None)


def test_parse_accepts_fenced_json():
    t, lines = parse_summary_json('```json\n{"title_ko":"제목","summary":["a","b","c"]}\n```')
    assert t == "제목" and lines == ["a", "b", "c"]


def test_parse_rejects_bad_json_and_wrong_line_count():
    for bad in ["not json", '{"title_ko":"t","summary":["a","b"]}',
                '{"title_ko":"t","summary":["a","b","c","d"]}', '{"summary":["a","b","c"]}',
                '{"title_ko":"t","summary":["a","","c"]}', '{"title_ko":"t","summary":["a","b",3]}',
                '[1,2]', '{"title_ko":"","summary":["a","b","c"]}']:
        with pytest.raises(SummaryError):
            parse_summary_json(bad)


def test_estimate_cost_uses_haiku_prices(cfg):
    assert estimate_cost(1_000_000, 1_000_000, cfg) == pytest.approx(0.60)


async def test_budget_exceeded_pauses(conn, cfg):
    add_usage(conn, "2026-12", 0, 0, 2.0)
    client = FakeClient()
    s = Summarizer(client, cfg, conn)
    with pytest.raises(SummaryPaused) as e:
        await s.summarize("t", "body", NOW)
    assert e.value.reason == "budget" and s.paused_reason() == "budget"
    assert client.calls == []


async def test_budget_pause_clears_on_new_month(conn, cfg):
    add_usage(conn, "2026-12", 0, 0, 2.0)
    s = Summarizer(FakeClient(), cfg, conn)
    with pytest.raises(SummaryPaused):
        await s.summarize("t", "body", NOW)
    nxt = NOW.replace(year=2027, month=1)
    r = await s.summarize("t", "body", nxt)
    assert r.title_ko == "제목" and s.paused_reason() is None


async def test_credit_error_pauses(conn, cfg):
    exc = status_exc(anthropic.BadRequestError, 400, "Your credit balance is too low")
    s = Summarizer(FakeClient(exc=exc), cfg, conn)
    with pytest.raises(SummaryPaused) as e:
        await s.summarize("t", "body", NOW)
    assert e.value.reason == "credit" and s.paused_reason() == "credit"
    with pytest.raises(SummaryPaused):  # stays paused without calling again
        await s.summarize("t", "body", NOW)


async def test_http_402_pauses_credit(conn, cfg):
    exc = status_exc(anthropic.APIStatusError, 402, "payment required")
    s = Summarizer(FakeClient(exc=exc), cfg, conn)
    with pytest.raises(SummaryPaused) as e:
        await s.summarize("t", "body", NOW)
    assert e.value.reason == "credit"


async def test_other_errors_are_summary_error(conn, cfg):
    for exc in [status_exc(anthropic.BadRequestError, 400, "invalid thing"),
                status_exc(anthropic.InternalServerError, 500, "boom"),
                anthropic.APIConnectionError(
                    request=httpx2.Request("POST", "https://api.anthropic.com"))]:
        s = Summarizer(FakeClient(exc=exc), cfg, conn)
        with pytest.raises(SummaryError):
            await s.summarize("t", "body", NOW)
        assert s.paused_reason() is None


async def test_credit_pause_cleared_on_restart(conn, cfg):
    set_meta(conn, "summary_paused", "credit")
    s = Summarizer(FakeClient(), cfg, conn)
    assert s.paused_reason() is None
    assert (await s.summarize("t", "body", NOW)).lines == ["a", "b", "c"]


async def test_no_client_pauses_credit(conn, cfg):
    s = Summarizer(None, cfg, conn)
    with pytest.raises(SummaryPaused) as e:
        await s.summarize("t", "body", NOW)
    assert e.value.reason == "credit" and s.paused_reason() == "credit"


async def test_success_records_usage_and_request_shape(conn, cfg):
    client = FakeClient(in_tok=5000, out_tok=300)
    s = Summarizer(client, cfg, conn)
    r = await s.summarize("t", "body", NOW)
    assert r.lines == ["a", "b", "c"] and (r.input_tokens, r.output_tokens) == (5000, 300)
    assert month_cost(conn, "2026-12") == pytest.approx(0.00065)
    assert client.calls == [dict(
        model=cfg.model, max_tokens=600, system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": "원제: t\n\n본문:\nbody"}],
        thinking={"type": "disabled"}, output_config={"effort": "low"})]


async def test_bad_json_still_records_usage(conn, cfg):
    s = Summarizer(FakeClient(text="nope", in_tok=1000, out_tok=100), cfg, conn)
    with pytest.raises(SummaryError):
        await s.summarize("t", "body", NOW)
    assert month_cost(conn, "2026-12") > 0


async def test_refusal_and_max_tokens_raise_after_usage(conn, cfg):
    for reason in ("refusal", "max_tokens"):
        s = Summarizer(FakeClient(stop_reason=reason, in_tok=1000, out_tok=0), cfg, conn)
        with pytest.raises(SummaryError):
            await s.summarize("t", "body", NOW)
    assert month_cost(conn, "2026-12") == pytest.approx(2 * 1000 * 0.10 / 1e6)


async def test_text_blocks_joined_ignoring_others(conn, cfg):
    client = FakeClient()
    client._resp.content = [SimpleNamespace(type="thinking", thinking="x"),
                            SimpleNamespace(type="text", text=OK_TEXT[:10]),
                            SimpleNamespace(type="text", text=OK_TEXT[10:])]
    r = await Summarizer(client, cfg, conn).summarize("t", "body", NOW)
    assert r.title_ko == "제목"


def test_extract_article_text_truncates():
    big_html = "<html><body><article>" + "<p>" + ("가나다라마바사 " * 40 + "</p>") * 200 + "</article></body></html>"
    out = extract_article_text(big_html, 20000)
    assert 0 < len(out) <= 20000
    assert len(extract_article_text(big_html, 100)) <= 100


def test_extract_article_text_failure_returns_empty():
    assert extract_article_text("", 100) == ""
    assert extract_article_text(None, 100) == ""  # type: ignore[arg-type]


def test_paused_reason_with_now_ignores_budget_pause_from_previous_month(conn, cfg):
    s = Summarizer(None, cfg, conn)
    set_meta(conn, "summary_paused", "budget:2026-11")
    assert s.paused_reason() == "budget"            # now 없이 부르면 기존 동작
    assert s.paused_reason(NOW) is None             # NOW = 2026-12 (KST)
    set_meta(conn, "summary_paused", "budget:2026-12")
    assert s.paused_reason(NOW) == "budget"
    set_meta(conn, "summary_paused", "credit")
    assert s.paused_reason(NOW) == "credit"
