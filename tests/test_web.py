import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.routing import Mount

import app.main as main
import app.web as web
from app.config import Settings
from app.db import SourceStatus, insert_post, save_source_status
from app.models import RawItem

CONFIG = str(Path(__file__).parent.parent / "config.yaml")


@pytest.fixture
def app(tmp_path):
    s = Settings(_env_file=None, telegram_bot_token="tok", telegram_chat_id=42,
                 db_path=str(tmp_path / "data" / "w.db"), config_path=CONFIG)
    return main.create_app(s, start_background=False)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def seed(app, n=1, company="OpenAI", url="https://openai.com/x/{i}", title="Post {i}", start=0):
    ctx = app.state.ctx
    now = ctx.now()
    ids = []
    for i in range(start, start + n):
        item = RawItem(source="openai", company=company, title=title.format(i=i),
                       url=url.format(i=i), published_at=now - timedelta(minutes=i),
                       precision="time", excerpt="")
        ids.append(insert_post(ctx.conn, item, f"k{company}{i}", now, "pending", "pending"))
    ctx.conn.commit()
    return ids


def test_only_get_routes_exist(client):
    for route in client.app.routes:
        if isinstance(route, Mount):
            continue  # StaticFiles: GET/HEAD만 처리
        assert getattr(route, "methods", {"GET"}) <= {"GET", "HEAD"}, route.path
    mounts = [r for r in client.app.routes if isinstance(r, Mount)]
    assert [m.path for m in mounts] == ["/static"]
    assert client.post("/api/posts").status_code == 405
    assert client.post("/static/app.js").status_code == 405


def test_robots_and_noindex(client):
    r = client.get("/robots.txt")
    assert r.text == "User-agent: *\nDisallow: /\n" and r.headers["x-robots-tag"] == "noindex"


def test_noindex_on_all_responses(client):
    for path in ["/", "/healthz", "/api/status", "/static/app.js", "/nope", "/static/missing.js"]:
        assert client.get(path).headers["x-robots-tag"] == "noindex", path


def test_index_and_healthz(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert client.get("/healthz").json() == {"ok": True}


def test_healthz_503_when_db_fails(client):
    client.app.state.ctx.conn.close()
    assert client.get("/healthz").status_code == 503


def test_posts_api_shape_and_paging(client):
    seed(client.app, 60)
    j = client.get("/api/posts").json()
    assert len(j["posts"]) == 50 and "ask_prompt" in j["posts"][0]
    nxt = client.get(f"/api/posts?before={j['posts'][-1]['id']}").json()
    assert len(nxt["posts"]) == 10
    assert set(j["stats"]["per_company_week"]) == {"OpenAI", "Google", "xAI", "Anthropic"}


def test_posts_limit_clamped(client):
    seed(client.app, 120)
    assert len(client.get("/api/posts?limit=1000").json()["posts"]) == 100
    assert len(client.get("/api/posts?limit=0").json()["posts"]) == 1
    assert len(client.get("/api/posts?limit=-5").json()["posts"]) == 1


def test_posts_company_and_query_filters(client):
    seed(client.app, 2, company="OpenAI", title="alpha {i}")
    seed(client.app, 2, company="xAI", title="beta {i}", url="https://x.ai/{i}", start=10)
    posts = lambda qs: client.get("/api/posts" + qs).json()["posts"]
    assert {p["company"] for p in posts("?company=xAI")} == {"xAI"}
    assert len(posts("?company=all")) == 4
    assert len(posts("?company=Bogus")) == 4
    assert len(posts("?q=alpha")) == 2
    assert len(posts("?q=%20%20")) == 4
    assert len(posts("?q=%20beta%20")) == 2


def test_posts_api_drops_non_https_url(client):
    seed(client.app, 1, url="javascript:alert({i})")
    assert client.get("/api/posts").json()["posts"][0]["url"] is None


def test_status_hides_error_text(client):
    ctx = client.app.state.ctx
    save_source_status(ctx.conn, SourceStatus(
        source="openai", last_run_at=ctx.now(), last_success_at=None, consecutive_failures=3,
        last_error="403 Forbidden secret detail", last_item_count=0, alerted=True))
    r = client.get("/api/status")
    assert "403 Forbidden secret detail" not in r.text
    assert '"ok":false' in r.text.replace(" ", "")
    j = r.json()
    assert set(j) == {"sources", "summary_paused"} and j["summary_paused"] is False
    assert set(j["sources"][0]) == {"name", "company", "ok", "last_success_at"}
    others = [s for s in j["sources"] if s["name"] != "openai"]
    assert others and all(s["ok"] for s in others)


def test_status_reports_pause_and_ignores_stale_budget(client):
    from app.db import set_meta
    from app.summarizer import PAUSE_KEY

    ctx = client.app.state.ctx
    set_meta(ctx.conn, PAUSE_KEY, "credit")
    assert client.get("/api/status").json()["summary_paused"] is True
    set_meta(ctx.conn, PAUSE_KEY, "budget:2000-01")
    assert client.get("/api/status").json()["summary_paused"] is False


def test_stream_429_when_limit_reached(client):
    broker = client.app.state.broker
    for _ in range(3):
        broker.subscribe("9.9.9.9")
    r = client.get("/api/stream", headers={"X-Forwarded-For": " 9.9.9.9 , 1.1.1.1"})
    assert r.status_code == 429 and r.headers["x-robots-tag"] == "noindex"
    broker.subscribe("1.1.1.1")  # 다른 IP는 허용됨


def test_client_ip_prefers_first_forwarded_value():
    class Req:
        def __init__(self, headers, host):
            self.headers = headers
            self.client = type("C", (), {"host": host})()

    assert web.client_ip(Req({"x-forwarded-for": " 5.5.5.5 , 6.6.6.6"}, "10.0.0.1")) == "5.5.5.5"
    assert web.client_ip(Req({}, "10.0.0.1")) == "10.0.0.1"


class FakeRequest:
    def __init__(self):
        self.disconnected = False

    async def is_disconnected(self):
        return self.disconnected


async def test_sse_events_format_ping_and_unsubscribe(monkeypatch):
    from app.events import EventBroker

    monkeypatch.setattr(web, "PING_INTERVAL_SEC", 0.01)
    broker = EventBroker()
    q = broker.subscribe("1.1.1.1")
    req = FakeRequest()
    gen = web.sse_events(req, broker, "1.1.1.1", q)
    assert await anext(gen) == ": ping\n\n"
    broker.publish("post_added", {"id": 1, "title": "한글"})
    assert await anext(gen) == 'event: post_added\ndata: {"id": 1, "title": "한글"}\n\n'
    assert broker._subs
    req.disconnected = True
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    assert not broker._subs


async def test_sse_unsubscribes_when_generator_closed():
    from app.events import EventBroker

    broker = EventBroker()
    q = broker.subscribe("1.1.1.1")
    gen = web.sse_events(FakeRequest(), broker, "1.1.1.1", q)
    task = asyncio.ensure_future(anext(gen))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await gen.aclose()
    assert not broker._subs


async def test_stream_response_headers(app, monkeypatch):
    async with app.router.lifespan_context(app):
        scope = {"type": "http", "method": "GET", "path": "/api/stream", "headers": [],
                 "client": ("3.3.3.3", 1), "app": app, "query_string": b""}
        req = web.Request(scope)
        resp = await web.api_stream(req)
        assert resp.media_type == "text/event-stream"
        assert resp.headers["cache-control"] == "no-cache"
        assert resp.headers["x-accel-buffering"] == "no"
        assert app.state.broker._subs
        resp._cleanup()  # 본문을 한 번도 읽지 않아도 정리된다
        assert not app.state.broker._subs
        resp._cleanup()  # 멱등


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_stream_releases_slot_when_send_fails(app, spec_version):
    async with app.router.lifespan_context(app):
        scope = {"type": "http", "method": "GET", "path": "/api/stream", "headers": [],
                 "client": ("9.9.9.9", 1), "app": app, "query_string": b"",
                 "asgi": {"version": "3.0", "spec_version": spec_version}}
        resp = await web.api_stream(web.Request(scope))
        assert app.state.broker._subs

        async def receive():
            await asyncio.sleep(3600)

        async def send(message):
            raise OSError("client gone")

        with pytest.raises(Exception):
            await resp(scope, receive, send)
        assert not app.state.broker._subs


def test_docs_and_openapi_not_exposed(client):
    for path in ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"]:
        assert client.get(path).status_code == 404, path
