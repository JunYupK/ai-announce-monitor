import asyncio
import logging
import os
import random
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Awaitable, Callable

import anthropic
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import Settings, SourceConfig, load_config
from app.db import connect, init_schema
from app.events import EventBroker
from app.pipeline import Context, process_pending, run_source
from app.sources.http import make_client
from app.summarizer import Summarizer
from app.telegram import TelegramClient, run_bot
from app.web import STATIC_DIR, NoIndexMiddleware, router

log = logging.getLogger(__name__)

PENDING_INTERVAL_SEC = 300


def _setup_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx는 INFO에 전체 URL을 찍는데 텔레그램 URL에는 봇 토큰이 들어 있다
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _check_data_dir(db_path: str) -> None:
    d = os.path.dirname(os.path.abspath(db_path))
    os.makedirs(d, exist_ok=True)
    if not os.access(d, os.W_OK | os.X_OK):
        raise RuntimeError(
            f"데이터 디렉터리에 쓸 수 없음: {d}. 컨테이너 사용자(uid 1000)가 쓸 수 있어야 해. "
            f"호스트에서 `sudo chown 1000:1000 {d}` 를 실행해줘")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def source_interval(source: SourceConfig, jitter_sec: int) -> float:
    return source.interval_sec + random.uniform(-jitter_sec, jitter_sec)


async def run_every(name: str, job: Callable[[], Awaitable[None]], *, first_delay: float,
                    interval: Callable[[], float], sleep=asyncio.sleep) -> None:
    """job을 주기적으로 실행한다. 예외는 기록하고 계속, 취소는 그대로 전파한다."""
    await sleep(first_delay)
    while True:
        try:
            await job()
        except Exception:
            log.exception("background job %s failed", name)
        await sleep(interval())


def _start_background(ctx: Context) -> list[asyncio.Task]:
    jitter = ctx.cfg.jitter_sec
    tasks = []
    for source in ctx.cfg.sources:
        tasks.append(asyncio.create_task(run_every(
            f"source:{source.name}", lambda s=source: run_source(ctx, s),
            first_delay=random.uniform(0, jitter),
            interval=lambda s=source: source_interval(s, jitter)),
            name=f"source:{source.name}"))
    tasks.append(asyncio.create_task(run_every(
        "process_pending", lambda: process_pending(ctx),
        first_delay=0, interval=lambda: PENDING_INTERVAL_SEC), name="process_pending"))
    tasks.append(asyncio.create_task(run_bot(ctx.tg, ctx.conn, ctx.cfg), name="telegram_bot"))
    return tasks


def create_app(settings: Settings | None = None, start_background: bool = True) -> FastAPI:
    _setup_logging()
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        s = settings or Settings()
        cfg = load_config(s.config_path)
        _check_data_dir(s.db_path)
        conn = connect(s.db_path)
        init_schema(conn)
        http = make_client(cfg.http_timeout_sec)
        client = anthropic.AsyncAnthropic(api_key=s.anthropic_api_key) if s.anthropic_api_key else None
        broker = EventBroker()
        ctx = Context(
            conn=conn, cfg=cfg, settings=s, http=http,
            summarizer=Summarizer(client, cfg, conn),
            tg=TelegramClient(s.telegram_bot_token, s.telegram_chat_id, http),
            broker=broker, now=_utcnow)
        app.state.ctx = ctx
        app.state.broker = broker
        app.state.tasks = _start_background(ctx) if start_background else []
        log.info("started (background=%s, sources=%d)", start_background, len(cfg.sources))
        try:
            yield
        finally:
            for t in app.state.tasks:
                t.cancel()
            await asyncio.gather(*app.state.tasks, return_exceptions=True)
            await http.aclose()
            if client is not None:
                await client.close()
            conn.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.add_middleware(NoIndexMiddleware)
    return app
