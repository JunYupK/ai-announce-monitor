import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.config import Settings
from app.events import EventBroker
from app.pipeline import Context

CONFIG = str(Path(__file__).parent.parent / "config.yaml")


def _settings(tmp_path, **kw):
    return Settings(_env_file=None, telegram_bot_token="tok", telegram_chat_id=42,
                    db_path=str(tmp_path / "data" / "m.db"), config_path=CONFIG, **kw)


def test_create_app_without_background_builds_context(tmp_path):
    app = main.create_app(_settings(tmp_path), start_background=False)
    with TestClient(app):
        ctx = app.state.ctx
        assert isinstance(ctx, Context) and isinstance(app.state.broker, EventBroker)
        assert ctx.broker is app.state.broker
        assert ctx.summarizer.client is None          # API 키 없음
        assert [s.name for s in ctx.cfg.sources][:1] == ["openai"]
        assert ctx.now().tzinfo is not None
        ctx.conn.execute("SELECT 1 FROM posts").fetchall()   # 스키마 초기화됨
        assert app.state.tasks == []
        http = ctx.http
    assert http.is_closed
    assert (tmp_path / "data" / "m.db").exists()


def test_create_app_with_api_key_builds_anthropic_client(tmp_path):
    app = main.create_app(_settings(tmp_path, anthropic_api_key="sk-test"),
                          start_background=False)
    with TestClient(app):
        assert app.state.ctx.summarizer.client is not None


async def test_create_app_starts_and_cancels_background_tasks(tmp_path, monkeypatch):
    started = []

    async def fake_run_source(ctx, source):
        started.append(source.name)

    async def fake_process_pending(ctx):
        started.append("pending")

    async def fake_run_bot(tg, conn, cfg):
        started.append("bot")
        await asyncio.Event().wait()

    monkeypatch.setattr(main, "run_source", fake_run_source)
    monkeypatch.setattr(main, "process_pending", fake_process_pending)
    monkeypatch.setattr(main, "run_bot", fake_run_bot)
    monkeypatch.setattr(main.random, "uniform", lambda a, b: 0.0)

    app = main.create_app(_settings(tmp_path))
    async with app.router.lifespan_context(app):
        tasks = list(app.state.tasks)
        for _ in range(20):
            await asyncio.sleep(0)
        names = {s.name for s in app.state.ctx.cfg.sources}
        assert names <= set(started) and "pending" in started and "bot" in started
        assert len(tasks) == len(names) + 2
    assert all(t.cancelled() for t in tasks)


async def test_loop_survives_exceptions_and_propagates_cancel():
    calls = []
    delays = []

    async def job():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("boom")

    async def fake_sleep(d):
        delays.append(d)
        if len(calls) >= 3:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    with pytest.raises(asyncio.CancelledError):
        await main.run_every("t", job, first_delay=1.5, interval=lambda: 7.0, sleep=fake_sleep)
    assert len(calls) == 3 and delays == [1.5, 7.0, 7.0, 7.0]


def test_source_interval_is_jittered(monkeypatch):
    from app.config import SourceConfig

    src = SourceConfig("xai", "xAI", "xai", "https://x.ai/news", 900)
    seen = []
    monkeypatch.setattr(main.random, "uniform", lambda a, b: seen.append((a, b)) or b)
    assert main.source_interval(src, 30) == 930
    assert seen == [(-30, 30)]


def test_unwritable_data_dir_gives_clear_error(tmp_path, monkeypatch):
    monkeypatch.setattr(main.os, "access", lambda path, mode: False)
    app = main.create_app(_settings(tmp_path), start_background=False)
    with pytest.raises(RuntimeError) as ei:
        with TestClient(app):
            pass
    msg = str(ei.value)
    assert str(tmp_path / "data") in msg and "chown 1000:1000" in msg
