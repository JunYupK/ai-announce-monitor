import asyncio
import json
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse

from app.db import COMPANIES, all_source_status, list_posts, stats
from app.events import EventBroker, TooManyConnections
from app.pipeline import post_json

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
INDEX_HTML = BASE_DIR / "templates" / "index.html"

PING_INTERVAL_SEC = 15.0
DEFAULT_LIMIT = 50
MAX_LIMIT = 100

router = APIRouter()


class NoIndexMiddleware:
    """모든 응답(정적 파일·오류 포함)에 X-Robots-Tag: noindex를 붙인다."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-robots-tag", b"noindex"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)


def client_ip(request: Request) -> str:
    # X-Forwarded-For를 신뢰하는 이유: 앱이 127.0.0.1 / 사설 Docker 네트워크에만 바인딩되고
    # 앞단 Caddy가 이 헤더를 덮어쓰기 때문. 포트를 외부에 직접 노출하면 안 된다.
    xff = request.headers.get("x-forwarded-for")
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    return request.client.host if request.client else "unknown"


@router.get("/")
async def index():
    return FileResponse(INDEX_HTML, media_type="text/html")


@router.get("/robots.txt")
async def robots():
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


@router.get("/healthz")
async def healthz(request: Request):
    try:
        request.app.state.ctx.conn.execute("SELECT 1").fetchone()
    except Exception:
        return JSONResponse({"ok": False}, status_code=503)
    return {"ok": True}


@router.get("/api/posts")
async def api_posts(request: Request, limit: int = DEFAULT_LIMIT, before: int | None = None,
                    company: str | None = None, q: str | None = None):
    ctx = request.app.state.ctx
    limit = max(1, min(limit, MAX_LIMIT))
    if company not in COMPANIES:
        company = None
    q = (q or "").strip() or None
    posts = list_posts(ctx.conn, limit=limit, before_id=before, company=company, q=q)
    return {"posts": [post_json(p, ctx.cfg) for p in posts],
            "stats": stats(ctx.conn, ctx.now())}


@router.get("/api/status")
async def api_status(request: Request):
    ctx = request.app.state.ctx
    by_name = {s.source: s for s in all_source_status(ctx.conn)}
    sources = []
    for src in ctx.cfg.sources:
        st = by_name.get(src.name)
        sources.append({
            "name": src.name,
            "company": src.company,
            "ok": st is None or st.consecutive_failures == 0,
            "last_success_at": st.last_success_at.isoformat() if st and st.last_success_at else None,
        })
    paused = ctx.summarizer.paused_reason(now=ctx.now()) is not None
    return {"sources": sources, "summary_paused": paused}


def sse_message(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def sse_events(request: Request, broker: EventBroker, ip: str, q: asyncio.Queue):
    try:
        while not await request.is_disconnected():
            try:
                event, data = await asyncio.wait_for(q.get(), timeout=PING_INTERVAL_SEC)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            yield sse_message(event, data)
    finally:
        broker.unsubscribe(ip, q)


class SSEResponse(StreamingResponse):
    """제너레이터가 시작되지 못하거나 전송이 실패해도 구독 슬롯을 반드시 반납한다."""

    def __init__(self, broker: EventBroker, ip: str, q: asyncio.Queue, content):
        super().__init__(content, media_type="text/event-stream",
                         headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
        self._cleanup = lambda: broker.unsubscribe(ip, q)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._cleanup()  # unsubscribe는 멱등


@router.get("/api/stream")
async def api_stream(request: Request):
    broker: EventBroker = request.app.state.broker
    ip = client_ip(request)
    try:
        q = broker.subscribe(ip)
    except TooManyConnections:
        return JSONResponse({"error": "too many connections"}, status_code=429)
    return SSEResponse(broker, ip, q, sse_events(request, broker, ip, q))
