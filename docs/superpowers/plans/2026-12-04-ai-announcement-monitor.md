# AI 발표 모니터 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** OpenAI·Google(Gemini·DeepMind)·xAI·Anthropic 공식 발표를 5분 단위로 감지해, Claude Haiku로 번역 제목+3줄 요약을 만들고, 텔레그램 알림과 공개 읽기 전용 대시보드(`https://ai.flight-friend.com`)로 전달한다.

**Architecture:** Python 프로세스 하나(FastAPI + asyncio 백그라운드 루프)가 수집 → 중복 제거 → 알림 가드 → 요약 → 텔레그램/SSE 순으로 처리한다. 저장은 전용 SQLite. Docker Compose로 OCI ARM 서버에 올리고, 기존 Caddy에 사이트 블록을 추가한다.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, httpx, feedparser, selectolax, trafilatura, anthropic SDK, pydantic-settings, PyYAML, Playwright(chromium, xAI 전용), pytest, pytest-asyncio, respx

**Spec:** `docs/superpowers/specs/2026-12-04-ai-announcement-monitor-design.md` (계획은 이 문서를 근거로 한다. 두 문서를 같이 읽을 것.)

## Global Constraints

- Python 3.12, linux/arm64(aarch64)에서 빌드·실행 가능해야 함
- 수집 주기: openai·gemini·deepmind·anthropic 300초, xai 900초, 각 주기 ±30초 지터
- HTTP 타임아웃 20초, 브라우저 유사 User-Agent
- 요약 모델 `claude-haiku-5-5`, 단가 입력 $0.10/MTok·출력 $0.50/MTok, 월 예산 기본 $2
- 원문 본문 최대 20,000자, 요약은 정확히 3줄·한 줄 60자 안팎·사실만(시장 영향·평가·추측 금지), 제품명·회사명은 영어 유지
- 알림 가드: 첫 수집은 무알림, 게시 3일 초과 글 무알림, 한 수집에서 새 글 8건 초과 시 개별 알림 대신 경고 1통, 첫 수집 백필은 최근 10일만 요약
- 요약 재시도 최대 5회, 미발송 알림 재시도 창 24시간
- 소스 장애 경고: 연속 실패 30분 이상(300초 소스 6회, 900초 소스 2회), 파싱 결과 0건도 실패, 경고·복구 알림 각 1회
- 공개 엔드포인트는 조회 전용. 수집·요약·Claude 호출·알림 발송을 외부 요청으로 일으키는 경로 금지
- `robots.txt`는 `Disallow: /`, 모든 응답에 `X-Robots-Tag: noindex`
- SSE 동시 연결 전체 50, IP당 3
- `/api/status`에 오류 원문·API 키 상태·비용 노출 금지
- 화면·텔레그램 시각은 KST, 날짜만 있는 글은 "날짜만 공개"
- 텔레그램: 글당 1통, HTML parse mode, 설정된 `chat_id`에만 응답, 메시지 4,096자 이하
- 외부 텍스트는 항상 이스케이프, 링크는 `https://`로 시작할 때만
- 비밀값은 `.env`에만, git에는 `.env.example`
- 컨테이너 `cpus: 0.5`, `mem_limit: 768m`, 앱 포트 8090

## Review Focus

1. **피드 항목에 날짜가 없거나 파싱 불가** → 버리지 말고 감지 시각을 게시 시각으로 쓰고 `precision="time"`으로 저장·알림해야 한다. (Task 3 테스트 `test_rss_missing_date_uses_detected_time`)
2. **같은 글의 URL이 폴링마다 조금씩 다름**(utm 파라미터, `http`↔`https`, 끝 슬래시, `www.` 유무) → 같은 글로 보고 다시 알리지 않아야 한다. (Task 2 `test_url_key_ignores_tracking_and_scheme`)
3. **제목·요약에 `&`, `<`, `>` 또는 매우 긴 문자열** → 텔레그램이 HTML 파싱 오류(400)로 거부하지 않고, 4,096자 안으로 잘려서 발송돼야 한다. (Task 8 `test_format_escapes_and_truncates`)
4. **Claude가 JSON이 아닌 응답이나 3줄이 아닌 요약을 반환** → 예외로 죽지 않고 실패로 처리해 재시도 → 원제 알림 대체로 가야 한다. (Task 7 `test_parse_rejects_bad_json_and_wrong_line_count`)
5. **글 저장 직후·발송 전에 프로세스 재시작** → 재시작 후 한 번만 발송돼야 한다(누락도 중복도 없이). (Task 10 `test_restart_between_insert_and_notify_sends_once`)

---

## File Structure

```
pyproject.toml              의존성, pytest 설정
config.yaml                 소스 목록, 주기, 예산, 프롬프트 템플릿
.env.example                비밀값 템플릿
Dockerfile, docker-compose.yml, deploy/Caddyfile.snippet, README.md
app/
  config.py                 Settings(.env) + AppConfig(config.yaml)
  models.py                 RawItem, Post, SourceStatus
  urlkey.py                 URL 정규화, 중복 키
  db.py                     SQLite 스키마와 조회/갱신 함수 전부
  sources/
    http.py                 fetch_text (공통 httpx)
    rss.py                  RSS 파서 (openai, gemini, deepmind)
    anthropic_news.py       anthropic.com/news 파서
    xai_news.py             x.ai/news 파서 + Playwright 대체
    __init__.py             collect(source_cfg, ctx) 디스패치
  guards.py                 알림 가드 판단
  summarizer.py             본문 추출, Claude 호출, JSON 파싱, 예산
  prompt.py                 "Claude에게 물어보기" 프롬프트 렌더링
  telegram.py               메시지 포맷, 발송/수정, 봇 롱폴링
  health.py                 소스 상태 기록, 경고/복구 판단
  events.py                 SSE 브로커(연결 제한)
  pipeline.py               수집~발송 오케스트레이션, 재시도 처리
  web.py                    FastAPI 라우트(읽기 전용)
  main.py                   앱 생성, lifespan에서 루프 시작
  templates/index.html, static/app.js, static/app.css
tests/
  fixtures/                 실제 응답 스냅샷 + 손으로 만든 최소 샘플
  test_*.py
```

---

### Task 1: 프로젝트 골격, 설정, DB 스키마

**Files:**
- Create: `pyproject.toml`, `config.yaml`, `.env.example`, `.gitignore`, `app/__init__.py`, `app/config.py`, `app/models.py`, `app/db.py`
- Test: `tests/test_config.py`, `tests/test_db.py`

**Interfaces:**
- Produces:
  - `app.config.Settings` (pydantic-settings, `.env`): `anthropic_api_key: str | None = None`, `telegram_bot_token: str`, `telegram_chat_id: int`, `base_url: str = "https://ai.flight-friend.com"`, `db_path: str = "data/monitor.db"`, `config_path: str = "config.yaml"`
  - `app.config.SourceConfig` (dataclass): `name: str`, `company: str`, `kind: Literal["rss","anthropic","xai"]`, `url: str`, `interval_sec: int`
  - `app.config.AppConfig` (dataclass): `sources: list[SourceConfig]`, `ask_prompt: str`, `model: str = "claude-haiku-5-5"`, `price_in_per_mtok: float = 0.10`, `price_out_per_mtok: float = 0.50`, `monthly_budget_usd: float = 2.0`, `article_max_chars: int = 20000`, `freshness_days: int = 3`, `burst_threshold: int = 8`, `backfill_days: int = 10`, `summary_max_attempts: int = 5`, `notify_retry_hours: int = 24`, `jitter_sec: int = 30`, `http_timeout_sec: int = 20`
  - `app.config.load_config(path: str) -> AppConfig`
  - `app.models.RawItem` (frozen dataclass): `source: str`, `company: str`, `title: str`, `url: str | None`, `published_at: datetime` (UTC aware), `precision: Literal["time","date"]`, `excerpt: str = ""`
  - `app.models.Post` (dataclass): `id: int`, `source`, `company`, `url: str | None`, `url_key: str`, `title`, `title_ko: str | None`, `summary: list[str] | None`, `published_at: datetime`, `precision`, `detected_at: datetime`, `summary_status: Literal["pending","done","failed","skipped"]`, `summary_attempts: int`, `notify_state: Literal["pending","sent","skipped"]`, `notified_at: datetime | None`, `telegram_message_id: int | None`, `excerpt: str`
  - `app.models.SourceStatus` (dataclass): `source`, `last_run_at`, `last_success_at`, `consecutive_failures: int`, `last_error: str | None`, `last_item_count: int`, `alerted: bool`
  - `app.db.connect(path: str) -> sqlite3.Connection` (WAL, `row_factory=sqlite3.Row`, 디렉터리 자동 생성)
  - `app.db.init_schema(conn) -> None` — 테이블 `posts`(spec §6.11 컬럼 + `notify_state`, `url_key UNIQUE`), `source_status`, `api_usage(month PK, input_tokens, output_tokens, est_cost_usd)`, `meta(key PK, value)`
  - `app.db.insert_post(conn, item: RawItem, url_key: str, detected_at: datetime, summary_status: str, notify_state: str) -> int | None` (중복이면 None)
  - `app.db.url_key_exists(conn, url_key: str) -> bool`
  - `app.db.has_any_post(conn, source: str) -> bool`
  - `app.db.get_post(conn, post_id: int) -> Post | None`
  - `app.db.list_posts(conn, limit: int = 50, before_id: int | None = None, company: str | None = None, q: str | None = None) -> list[Post]` — 정렬: `published_at DESC, id DESC`, `q`는 title/title_ko/summary LIKE
  - `app.db.set_summary(conn, post_id: int, title_ko: str, summary: list[str]) -> None` (status=done)
  - `app.db.bump_summary_attempt(conn, post_id: int, max_attempts: int) -> None` (attempts+1, max 도달 시 status=failed)
  - `app.db.posts_needing_summary(conn, max_attempts: int) -> list[Post]` (status=pending, attempts<max)
  - `app.db.posts_needing_notify(conn, now: datetime, retry_hours: int) -> list[Post]` (notify_state=pending, detected_at ≥ now−retry_hours)
  - `app.db.mark_notified(conn, post_id: int, message_id: int, at: datetime) -> None`
  - `app.db.add_usage(conn, month: str, input_tokens: int, output_tokens: int, cost_usd: float) -> None`, `app.db.month_cost(conn, month: str) -> float`
  - `app.db.get_meta(conn, key) -> str | None`, `app.db.set_meta(conn, key, value: str | None) -> None`
  - `app.db.get_source_status(conn, source) -> SourceStatus | None`, `app.db.save_source_status(conn, st: SourceStatus) -> None`, `app.db.all_source_status(conn) -> list[SourceStatus]`
  - `app.db.stats(conn, now: datetime) -> dict` — 키: `today`, `week`, `top_company`, `per_company_week` (dict[str,int], 4개 회사 모두 포함, 0 포함), `last_checked` (모든 source의 max last_run_at). "오늘"·"이번 주(최근 7일)"는 KST 기준.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
# tests/test_config.py
def test_load_config_has_five_sources_with_intervals(tmp_path):
    cfg = load_config("config.yaml")
    names = {s.name: s for s in cfg.sources}
    assert set(names) == {"openai", "gemini", "deepmind", "anthropic", "xai"}
    assert names["openai"].url == "https://openai.com/news/rss.xml"
    assert names["gemini"].url == "https://blog.google/products/gemini/rss/"
    assert names["deepmind"].url == "https://deepmind.google/blog/rss.xml"
    assert names["anthropic"].url == "https://www.anthropic.com/news"
    assert names["xai"].url == "https://x.ai/news"
    assert names["xai"].interval_sec == 900
    assert all(names[n].interval_sec == 300 for n in ["openai","gemini","deepmind","anthropic"])
    assert names["gemini"].company == "Google" and names["deepmind"].company == "Google"
    assert "{summary_lines}" in cfg.ask_prompt and cfg.model == "claude-haiku-5-5"

# tests/test_db.py
def test_insert_post_dedups_on_url_key(conn, raw_item):
    a = insert_post(conn, raw_item, "openai:openai.com/index/x", NOW, "pending", "pending")
    b = insert_post(conn, raw_item, "openai:openai.com/index/x", NOW, "pending", "pending")
    assert isinstance(a, int) and b is None

def test_posts_needing_notify_respects_24h_window(conn, raw_item): ...
    # detected 25시간 전 pending 글은 제외, 1시간 전 글은 포함

def test_stats_counts_today_in_kst(conn): ...
    # UTC 2026-12-03T16:30Z(=KST 12/4 01:30) 글은 now=KST 12/4 10:00 기준 today에 포함
    # per_company_week에 xAI가 0으로 포함
```

`config.yaml`의 `ask_prompt` 기본값(spec §5 형식 그대로):

```yaml
ask_prompt: |
  {company}이 {date}에 공식 발표를 냈어.

  제목: {title_ko}
  (원제: {title})
  요약:
  {summary_lines}
  원문: {url}

  이게 시장에 영향이 있을까? 관련 종목이나 섹터가 있으면 알려줘.
```

- [ ] **Step 2: 실패 확인** — Run: `pytest tests/test_config.py tests/test_db.py -v` / Expected: ImportError로 FAIL
- [ ] **Step 3: 위 Interfaces대로 `app/config.py`, `app/models.py`, `app/db.py` 구현.** datetime은 DB에 ISO8601 UTC 문자열로 저장, summary는 JSON 문자열.
- [ ] **Step 4: 통과 확인** — Run: `pytest tests/test_config.py tests/test_db.py -v` / Expected: PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: 프로젝트 골격, 설정, SQLite 스키마"`

---

### Task 2: URL 정규화와 중복 키

**Files:**
- Create: `app/urlkey.py`
- Test: `tests/test_urlkey.py`

**Interfaces:**
- Produces: `normalize_url(url: str) -> str`, `normalize_title(title: str) -> str`, `make_url_key(source: str, url: str | None, title: str) -> str`
  - URL 있으면 `f"{source}:{normalize_url(url)}"`, 없으면 `f"{source}:title:{normalize_title(title)}"`
  - `normalize_url`: scheme·`www.` 제거, 호스트 소문자, 쿼리·프래그먼트 제거, 끝 슬래시 제거
  - `normalize_title`: 소문자, 영숫자 외 문자는 `-`, 연속 `-` 축약, 앞뒤 `-` 제거

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_url_key_ignores_tracking_and_scheme():
    a = make_url_key("openai", "https://openai.com/index/foo/?utm_source=rss#x", "Foo")
    b = make_url_key("openai", "http://www.openai.com/index/foo", "Foo")
    assert a == b == "openai:openai.com/index/foo"

def test_url_key_falls_back_to_title():
    assert make_url_key("xai", None, "Introducing Grok 4.7!") == "xai:title:introducing-grok-4-7"

def test_same_url_different_source_is_different_key():
    assert make_url_key("openai", "https://x.com/a", "t") != make_url_key("anthropic", "https://x.com/a", "t")
```

- [ ] **Step 2: 실패 확인** — `pytest tests/test_urlkey.py -v` → FAIL
- [ ] **Step 3: `app/urlkey.py` 구현** (`urllib.parse`)
- [ ] **Step 4: 통과 확인** — PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: URL 정규화와 중복 키"`

---

### Task 3: HTTP 공통 + RSS 수집기 (OpenAI, Gemini, DeepMind)

**Files:**
- Create: `app/sources/__init__.py`, `app/sources/http.py`, `app/sources/rss.py`
- Create: `tests/fixtures/openai_rss.xml`, `tests/fixtures/gemini_rss.xml`, `tests/fixtures/deepmind_rss.xml`, `tests/fixtures/minimal_rss.xml`
- Test: `tests/test_rss.py`

**Interfaces:**
- Consumes: `RawItem`, `SourceConfig`
- Produces:
  - `app.sources.http.USER_AGENT: str` (최신 데스크톱 Chrome UA 문자열)
  - `app.sources.http.make_client(timeout_sec: int) -> httpx.AsyncClient` (UA 헤더, `follow_redirects=True`)
  - `app.sources.http.fetch_text(client, url: str) -> str` (HTTP 오류 시 `httpx.HTTPStatusError` 그대로)
  - `app.sources.rss.parse_rss(xml: str, source: SourceConfig, now: datetime) -> list[RawItem]`
  - `app.sources.collect(source: SourceConfig, client: httpx.AsyncClient, now: datetime) -> list[RawItem]` — `kind`별 디스패치(이 Task에선 rss만, 나머지는 Task 4·5에서 추가)

- [ ] **Step 1: 실제 응답 스냅샷 저장** — Run:
```bash
UA="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
curl -sL -A "$UA" https://openai.com/news/rss.xml -o tests/fixtures/openai_rss.xml
curl -sL -A "$UA" https://blog.google/products/gemini/rss/ -o tests/fixtures/gemini_rss.xml
curl -sL -A "$UA" https://deepmind.google/blog/rss.xml -o tests/fixtures/deepmind_rss.xml
```
  Expected: 세 파일 모두 `<rss` 또는 `<feed`로 시작. OpenAI가 403이면 그 사실을 기록하고 사용자에게 알린다(서버 IP에서 다시 시도 필요).
  `minimal_rss.xml`은 손으로 작성: 항목 2개, 하나는 `pubDate`가 `Wed, 02 Dec 2026 08:00:00 GMT`, 하나는 `pubDate` 없음. 제목에 `&amp;` 포함.

- [ ] **Step 2: 실패하는 테스트 작성**

```python
def test_parse_real_feeds_yield_items(src_openai, src_gemini, src_deepmind):
    for src, f in [(src_openai,"openai_rss.xml"),(src_gemini,"gemini_rss.xml"),(src_deepmind,"deepmind_rss.xml")]:
        items = parse_rss(read_fixture(f), src, NOW)
        assert len(items) >= 5
        assert all(i.url and i.url.startswith("https://") for i in items)
        assert all(i.published_at.tzinfo is not None and i.precision == "time" for i in items)
        assert all(i.company == src.company and i.source == src.name for i in items)

def test_rss_parses_pubdate_to_utc(src_openai):
    items = parse_rss(read_fixture("minimal_rss.xml"), src_openai, NOW)
    assert items[0].published_at == datetime(2026,12,2,8,0,tzinfo=timezone.utc)
    assert items[0].title == "A & B"

def test_rss_missing_date_uses_detected_time(src_openai):
    items = parse_rss(read_fixture("minimal_rss.xml"), src_openai, NOW)
    assert items[1].published_at == NOW and items[1].precision == "time"
```

- [ ] **Step 3: 실패 확인** — `pytest tests/test_rss.py -v` → FAIL
- [ ] **Step 4: 구현** — feedparser 사용. `excerpt`는 `summary` 필드에서 HTML 태그를 제거하고 앞 500자. `fetch_text`는 소스가 `ETag`/`Last-Modified`를 주면 다음 요청에 조건부 헤더를 붙이고, 304면 빈 목록 대신 직전 결과를 재사용하지 않고 "변경 없음"으로 처리한다(이때 health는 성공, item_count는 직전 값 유지). 이 부분이 복잡해지면 생략해도 된다(spec에서 선택 사항).
- [ ] **Step 5: 통과 확인** — PASS
- [ ] **Step 6: 커밋** — `git commit -m "feat: RSS 수집기"`

---

### Task 4: Anthropic 뉴스 수집기

**Files:**
- Create: `app/sources/anthropic_news.py`, `tests/fixtures/anthropic_news.html`
- Modify: `app/sources/__init__.py` (`kind == "anthropic"` 디스패치)
- Test: `tests/test_anthropic_news.py`

**Interfaces:**
- Produces: `parse_anthropic_news(html: str, source: SourceConfig) -> list[RawItem]`

- [ ] **Step 1: 스냅샷 저장 및 조사** — `curl -sL -A "$UA" https://www.anthropic.com/news -o tests/fixtures/anthropic_news.html`. 그다음 `https://www.anthropic.com/sitemap.xml`과 HTML 안의 내장 JSON(`__NEXT_DATA__`, `application/ld+json` 등)에 정확한 게시 시각이 있는지 확인한다. 있으면 그걸 쓰고 `precision="time"`, 없으면 화면의 날짜를 쓰고 `precision="date"`(published_at은 그 날짜 00:00 UTC). 무엇을 골랐는지 파서 상단 주석 한 줄로 남긴다.
- [ ] **Step 2: 실패하는 테스트 작성**

```python
def test_anthropic_news_parses_list(src_anthropic):
    items = parse_anthropic_news(read_fixture("anthropic_news.html"), src_anthropic)
    assert len(items) >= 5
    assert all(i.url.startswith("https://www.anthropic.com/") for i in items)
    assert all(i.company == "Anthropic" and i.precision in ("time","date") for i in items)
    assert len({i.url for i in items}) == len(items)   # 같은 글이 카드 여러 개로 중복되지 않음

def test_anthropic_news_empty_html_returns_empty(src_anthropic):
    assert parse_anthropic_news("<html></html>", src_anthropic) == []
```

- [ ] **Step 3: 실패 확인** → FAIL
- [ ] **Step 4: selectolax로 구현.** 상대 링크는 `https://www.anthropic.com` 기준으로 절대 URL로 만든다.
- [ ] **Step 5: 통과 확인** → PASS
- [ ] **Step 6: 커밋** — `git commit -m "feat: Anthropic 뉴스 수집기"`

---

### Task 5: xAI 뉴스 수집기 (HTTP 우선, Playwright 대체)

**Files:**
- Create: `app/sources/xai_news.py`, `tests/fixtures/xai_news_static.html`, `tests/fixtures/xai_news_rendered.html`
- Modify: `app/sources/__init__.py` (`kind == "xai"`)
- Test: `tests/test_xai_news.py`

**Interfaces:**
- Produces:
  - `parse_xai_news(html: str, source: SourceConfig) -> list[RawItem]` (`precision="date"`, 링크가 없으면 `url=None`)
  - `render_with_browser(url: str, timeout_sec: int) -> str` (Playwright chromium, headless, `networkidle` 대기, 브라우저는 매번 닫음)
  - `collect_xai(source, client, now) -> list[RawItem]` — `fetch_text` → 파싱해서 0건이거나 모든 항목의 url이 None이면 `render_with_browser` 결과로 다시 파싱

- [ ] **Step 1: 스냅샷 저장** — 정적: `curl -sL -A "$UA" https://x.ai/news -o tests/fixtures/xai_news_static.html`. 렌더링본: `python -c "import asyncio; from app.sources.xai_news import render_with_browser; open('tests/fixtures/xai_news_rendered.html','w').write(asyncio.run(render_with_browser('https://x.ai/news', 30)))"` (Step 3에서 `render_with_browser`를 먼저 구현한 뒤 실행해도 됨)
- [ ] **Step 2: 실패하는 테스트 작성**

```python
def test_xai_rendered_page_has_links_and_dates(src_xai):
    items = parse_xai_news(read_fixture("xai_news_rendered.html"), src_xai)
    assert len(items) >= 5
    assert all(i.company == "xAI" and i.precision == "date" for i in items)
    assert sum(1 for i in items if i.url) >= 1

async def test_collect_xai_falls_back_to_browser_when_static_has_no_links(src_xai, monkeypatch):
    # fetch_text는 링크 없는 HTML 반환, render_with_browser는 rendered 픽스처 반환하도록 monkeypatch
    items = await collect_xai(src_xai, client, NOW)
    assert render_called and len(items) >= 5
```

- [ ] **Step 3: 실패 확인** → FAIL
- [ ] **Step 4: 구현** — 정적 HTML에 링크가 있으면 브라우저를 띄우지 않는다(메모리 절약).
- [ ] **Step 5: 통과 확인** → PASS (렌더링 테스트는 픽스처 기반이라 브라우저 불필요)
- [ ] **Step 6: 커밋** — `git commit -m "feat: xAI 뉴스 수집기"`

---

### Task 6: 알림 가드

**Files:**
- Create: `app/guards.py`
- Test: `tests/test_guards.py`

**Interfaces:**
- Consumes: `RawItem`
- Produces:
  - `NotifyDecision` (dataclass): `notify: list[RawItem]`, `silent: list[RawItem]`, `burst_count: int` (0이면 burst 아님)
  - `decide_notifications(new_items: list[RawItem], *, first_run: bool, now: datetime, freshness_days: int, burst_threshold: int) -> NotifyDecision`
  - `should_backfill_summary(item: RawItem, now: datetime, backfill_days: int) -> bool`
  - 규칙 순서: `first_run`이면 전부 silent → 신선도 초과(게시 시각이 now−freshness_days 이전, date 정밀도는 날짜 단위 비교) silent → 남은 notify 후보가 `burst_threshold` 초과면 전부 silent + `burst_count=len(후보)`

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_first_run_is_silent():
    d = decide_notifications([item(hours_ago=1)], first_run=True, now=NOW, freshness_days=3, burst_threshold=8)
    assert d.notify == [] and len(d.silent) == 1 and d.burst_count == 0

def test_old_items_are_silent():
    d = decide_notifications([item(days_ago=4), item(hours_ago=2)], first_run=False, now=NOW, freshness_days=3, burst_threshold=8)
    assert len(d.notify) == 1 and len(d.silent) == 1

def test_date_precision_item_from_three_days_ago_still_notifies():
    d = decide_notifications([item(date_only_days_ago=3)], first_run=False, now=NOW, freshness_days=3, burst_threshold=8)
    assert len(d.notify) == 1

def test_burst_over_8_becomes_single_alert():
    d = decide_notifications([item(hours_ago=1) for _ in range(9)], first_run=False, now=NOW, freshness_days=3, burst_threshold=8)
    assert d.notify == [] and d.burst_count == 9

def test_exactly_8_is_not_burst():
    d = decide_notifications([item(hours_ago=1) for _ in range(8)], first_run=False, now=NOW, freshness_days=3, burst_threshold=8)
    assert len(d.notify) == 8 and d.burst_count == 0

def test_backfill_only_last_10_days():
    assert should_backfill_summary(item(days_ago=9), NOW, 10) is True
    assert should_backfill_summary(item(days_ago=11), NOW, 10) is False
```

- [ ] **Step 2: 실패 확인** → FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** → PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: 알림 폭탄 방지 가드"`

---

### Task 7: 요약기 (본문 추출, Claude 호출, 예산)

**Files:**
- Create: `app/summarizer.py`
- Test: `tests/test_summarizer.py`

**Interfaces:**
- Consumes: `AppConfig`, `db.add_usage`, `db.month_cost`, `db.get_meta`, `db.set_meta`
- Produces:
  - `SYSTEM_PROMPT: str` (아래 문구 그대로)
  - `SummaryResult` (dataclass): `title_ko: str`, `lines: list[str]`, `input_tokens: int`, `output_tokens: int`
  - 예외: `SummaryError(Exception)`, `SummaryPaused(Exception)` (속성 `reason: Literal["budget","credit"]`)
  - `extract_article_text(html: str, max_chars: int) -> str` (trafilatura, 실패 시 "")
  - `parse_summary_json(text: str) -> tuple[str, list[str]]` — 코드펜스가 둘러싸도 허용, `summary`가 정확히 3개의 비어 있지 않은 문자열이 아니면 `SummaryError`
  - `estimate_cost(input_tokens: int, output_tokens: int, cfg: AppConfig) -> float`
  - `class Summarizer(client: anthropic.AsyncAnthropic | None, cfg: AppConfig, conn)`
    - `paused_reason() -> str | None` (meta 키 `summary_paused`)
    - `async summarize(title: str, text: str, now: datetime) -> SummaryResult` — 순서: 일시정지 상태면 `SummaryPaused` → 이번 달(KST `YYYY-MM`) 비용이 예산 이상이면 meta에 `budget` 기록 후 `SummaryPaused("budget")` → API 호출(`max_tokens=600`) → 사용량 기록 → 파싱. 크레딧 부족 오류(`anthropic.BadRequestError`·`PermissionDeniedError` 중 메시지에 `credit` 포함, 또는 HTTP 402)는 meta에 `credit` 기록 후 `SummaryPaused("credit")`. 그 외 API·파싱 오류는 `SummaryError`.
    - `client is None`(API 키 없음)이면 항상 `SummaryPaused("credit")`
    - 일시정지 해제: 새 달이 되면 `budget` 사유는 자동 해제, `credit` 사유는 프로세스 재시작(키 교체·충전 후) 시 해제
  - 사용자 메시지 형식: `원제: {title}\n\n본문:\n{text}` (text가 비면 RSS excerpt를 호출 측이 넘김)

`SYSTEM_PROMPT` 문구:
```
너는 AI 기업의 공식 발표를 한국어로 정리한다.
규칙:
- 원문에 있는 사실만 쓴다. 시장 영향, 평가, 추측, 전망은 쓰지 않는다.
- 제품명과 회사명은 영어 그대로 둔다.
- title_ko: 원제를 자연스러운 한국어 제목으로 옮긴다.
- summary: 정확히 3줄. 각 줄은 60자 안팎의 명사형 문장.
- 출력은 JSON 하나만: {"title_ko": "...", "summary": ["...", "...", "..."]}
```

- [ ] **Step 1: 실패하는 테스트 작성** (Anthropic 클라이언트는 가짜 객체로 대체)

```python
def test_parse_accepts_fenced_json():
    t, lines = parse_summary_json('```json\n{"title_ko":"제목","summary":["a","b","c"]}\n```')
    assert t == "제목" and lines == ["a","b","c"]

def test_parse_rejects_bad_json_and_wrong_line_count():
    for bad in ["not json", '{"title_ko":"t","summary":["a","b"]}', '{"title_ko":"t","summary":["a","b","c","d"]}', '{"summary":["a","b","c"]}']:
        with pytest.raises(SummaryError): parse_summary_json(bad)

def test_estimate_cost_uses_haiku_prices(cfg):
    assert estimate_cost(1_000_000, 1_000_000, cfg) == pytest.approx(0.60)

async def test_budget_exceeded_pauses(conn, cfg):
    add_usage(conn, "2026-12", 0, 0, 2.0)
    s = Summarizer(fake_client_ok(), cfg, conn)
    with pytest.raises(SummaryPaused) as e: await s.summarize("t", "body", NOW)
    assert e.value.reason == "budget" and s.paused_reason() == "budget"

async def test_credit_error_pauses(conn, cfg):
    s = Summarizer(fake_client_raising_credit(), cfg, conn)
    with pytest.raises(SummaryPaused) as e: await s.summarize("t", "body", NOW)
    assert e.value.reason == "credit"

async def test_success_records_usage(conn, cfg):
    s = Summarizer(fake_client_ok(in_tok=5000, out_tok=300), cfg, conn)
    r = await s.summarize("t", "body", NOW)
    assert r.lines == ["a","b","c"] and month_cost(conn, "2026-12") == pytest.approx(0.00065)

def test_extract_article_text_truncates():
    assert len(extract_article_text(big_html, 20000)) <= 20000
```

- [ ] **Step 2: 실패 확인** → FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** → PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: Claude 요약기와 예산 가드"`

---

### Task 8: 프롬프트 렌더링 + 텔레그램

**Files:**
- Create: `app/prompt.py`, `app/telegram.py`
- Test: `tests/test_prompt.py`, `tests/test_telegram.py`

**Interfaces:**
- Consumes: `Post`, `AppConfig.ask_prompt`, `db.get_post`
- Produces:
  - `app.prompt.render_ask_prompt(post: Post, template: str) -> str` — `{date}`는 KST `YYYY-MM-DD`, `{summary_lines}`는 `- ` 접두 3줄, 요약이 없으면 `(요약 없음)`, `{title_ko}`가 없으면 원제
  - `app.telegram.format_kst_short(dt: datetime, precision: str) -> str` — time: `12/2 17:00`, date: `12/2`
  - `app.telegram.format_post_message(post: Post) -> str` — 요약 있음:
```
<b>[{company}]</b> {title_ko}
• {line1}
• {line2}
• {line3}
{kst_short} · <a href="{url}">원문 보기</a>
```
   요약 없음: 첫 줄 `<b>[{company}]</b> {title}`, 둘째 줄 `(요약 준비 중)`. url이 None이거나 `https://`로 시작하지 않으면 링크 부분 생략. 모든 외부 텍스트는 `html.escape`. 결과가 4,096자를 넘으면 요약 줄부터 잘라 맞춘다.
  - `app.telegram.post_keyboard(post_id: int, base_url: str) -> dict` — `[[{"text":"Claude 질문","callback_data":f"ask:{post_id}"}, {"text":"대시보드","url":f"{base_url}/#p-{post_id}"}]]`
  - `app.telegram.format_burst_message(company: str, source: str, count: int) -> str` — `"{company}({source}) 피드에서 새 글 {count}건이 한꺼번에 잡혔어. 사이트 개편일 수 있으니 대시보드에서 확인해줘"`
  - `class TelegramClient(token: str, chat_id: int, http: httpx.AsyncClient)`: `async send(text: str, keyboard: dict | None = None) -> int` (message_id 반환), `async edit(message_id: int, text: str, keyboard: dict | None = None) -> None`, `async get_updates(offset: int, timeout: int = 50) -> list[dict]`, `async answer_callback(callback_id: str) -> None`. 429·5xx·네트워크 오류는 1·2·4초 백오프로 최대 3회 재시도 후 `TelegramError`.
  - `async run_bot(tg: TelegramClient, conn, cfg: AppConfig) -> None` — 무한 롱폴링. `callback_data == "ask:<id>"`이고 보낸 사람 chat_id가 설정값일 때만 `<pre>{escape(prompt)}</pre>`를 보낸다. 다른 chat은 무시. 루프 오류는 로그 후 5초 쉬고 계속.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_render_ask_prompt_matches_spec_example(post_pqc, cfg):
    out = render_ask_prompt(post_pqc, cfg.ask_prompt)
    assert out.startswith("Anthropic이 2026-12-02에 공식 발표를 냈어.")
    assert "- 빅테크 8곳 공동 서명\n- NIST PQC 알고리즘 채택 지지\n- 구체적 시한은 없음" in out
    assert "원문: https://www.anthropic.com/news/joint-statement-post-quantum-cryptography" in out

def test_render_ask_prompt_without_summary(post_no_summary, cfg):
    assert "(요약 없음)" in render_ask_prompt(post_no_summary, cfg.ask_prompt)

def test_format_post_message_with_summary(post_pqc):
    msg = format_post_message(post_pqc)
    assert msg.startswith("<b>[Anthropic]</b> 양자내성암호(PQC) 전환 공동성명\n• 빅테크 8곳 공동 서명")
    assert msg.endswith('12/2 · <a href="https://www.anthropic.com/news/joint-statement-post-quantum-cryptography">원문 보기</a>')

def test_format_escapes_and_truncates(post_factory):
    p = post_factory(title_ko="A & <B>", summary=["x"*3000, "y"*3000, "z"*3000])
    msg = format_post_message(p)
    assert "A &amp; &lt;B&gt;" in msg and len(msg) <= 4096

def test_non_https_url_is_not_linked(post_factory):
    assert "<a " not in format_post_message(post_factory(url="javascript:alert(1)"))

async def test_bot_answers_only_configured_chat(...):
    # chat_id가 다른 callback → send 호출 0회, 같은 chat → <pre> 포함 send 1회
```

- [ ] **Step 2: 실패 확인** → FAIL
- [ ] **Step 3: 구현** (텔레그램 HTTP는 respx로 목)
- [ ] **Step 4: 통과 확인** → PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: 질문 프롬프트와 텔레그램 알림·봇"`

---

### Task 9: 소스 상태 감시

**Files:**
- Create: `app/health.py`
- Test: `tests/test_health.py`

**Interfaces:**
- Consumes: `db.get_source_status`, `db.save_source_status`, `SourceConfig`
- Produces:
  - `failures_to_alert(interval_sec: int) -> int` = `ceil(1800 / interval_sec)` (300→6, 900→2)
  - `HealthAlert` (dataclass): `kind: Literal["down","recovered"]`, `source: str`, `message: str`
  - `record_result(conn, source: SourceConfig, *, ok: bool, item_count: int, error: str | None, now: datetime) -> HealthAlert | None` — `ok and item_count == 0`도 실패로 취급(`error="파싱 결과 0건"`). 연속 실패가 임계치에 처음 도달할 때 `down` 1회(`alerted=True`), 그 뒤 첫 성공 때 `recovered` 1회.
  - 메시지: down `"⚠️ {company}({name}) 수집이 {n}회 연속 실패 중이야. 마지막 오류: {error[:200]}"`, recovered `"✅ {company}({name}) 수집이 복구됐어"`

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_alerts_once_after_six_failures_for_300s_source(conn, src_openai):
    alerts = [record_result(conn, src_openai, ok=False, item_count=0, error="403", now=NOW) for _ in range(8)]
    assert [a.kind for a in alerts if a] == ["down"] and alerts[5] is not None

def test_zero_items_counts_as_failure(conn, src_anthropic):
    for _ in range(5): assert record_result(conn, src_anthropic, ok=True, item_count=0, error=None, now=NOW) is None
    assert record_result(conn, src_anthropic, ok=True, item_count=0, error=None, now=NOW).kind == "down"

def test_recovery_alert_once(conn, src_xai):
    record_result(conn, src_xai, ok=False, item_count=0, error="x", now=NOW)
    assert record_result(conn, src_xai, ok=False, item_count=0, error="x", now=NOW).kind == "down"
    assert record_result(conn, src_xai, ok=True, item_count=7, error=None, now=NOW).kind == "recovered"
    assert record_result(conn, src_xai, ok=True, item_count=7, error=None, now=NOW) is None
```

- [ ] **Step 2: 실패 확인** → FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** → PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: 소스 장애 감시와 경고"`

---

### Task 10: 파이프라인과 스케줄러

**Files:**
- Create: `app/events.py`, `app/pipeline.py`, `app/main.py`
- Test: `tests/test_events.py`, `tests/test_pipeline.py`

**Interfaces:**
- Consumes: Task 1~9 전부
- Produces:
  - `app.events.EventBroker(max_total: int = 50, max_per_ip: int = 3)`: `subscribe(ip: str) -> asyncio.Queue` (한도 초과 시 `TooManyConnections`), `unsubscribe(ip: str, q) -> None`, `publish(event: str, data: dict) -> None` (모든 큐에 `put_nowait`, 가득 찬 큐는 건너뜀)
  - `app.pipeline.Context` (dataclass): `conn`, `cfg: AppConfig`, `settings: Settings`, `http: httpx.AsyncClient`, `summarizer: Summarizer`, `tg: TelegramClient`, `broker: EventBroker`, `now: Callable[[], datetime]`
  - `async run_source(ctx, source: SourceConfig) -> None` — 순서:
    1. `collect` (예외 → `record_result(ok=False)`, 경고 있으면 발송 후 종료)
    2. `record_result(ok=True, item_count=len(items))` → 경고 있으면 발송
    3. `first_run = not has_any_post(source.name)`. 새 항목 = url_key가 DB에 없는 것
    4. `decide_notifications` → notify는 `notify_state="pending"`, silent는 `"skipped"`. `summary_status`: notify는 `"pending"`, silent는 `should_backfill_summary`면 `"pending"` 아니면 `"skipped"`
    5. 삽입할 때마다 `broker.publish("post_added", post_json)`
    6. `burst_count > 0`이면 `format_burst_message` 1통
    7. notify 대상 각각 `deliver(ctx, post_id)`
  - `async deliver(ctx, post_id: int) -> None` — 요약이 pending이면 `summarize_post` 시도(실패해도 진행) → 다시 읽은 post로 `tg.send(format_post_message, post_keyboard)` → `mark_notified`. 이미 `notify_state="sent"`면 아무것도 안 함.
  - `async summarize_post(ctx, post_id: int) -> bool` — 원문 fetch → `extract_article_text`(비면 excerpt) → `summarize`, `SummaryError`면 즉시 1회 재시도 → 성공 시 `set_summary` + `publish("post_updated")` + `telegram_message_id`가 있으면 `tg.edit`. 실패하면 `bump_summary_attempt`. `SummaryPaused`는 attempts를 올리지 않고, 처음 멈출 때 텔레그램 `"요약 중단됨: 월 예산 초과"` 또는 `"요약 중단됨: API 크레딧 부족"` 1통(meta `summary_paused_alerted`로 중복 방지)
  - `async process_pending(ctx) -> None` — `posts_needing_notify` 각각 `deliver`. 그다음 `posts_needing_summary` 각각 `summarize_post`(일시정지 상태면 건너뜀)
  - `app.main.create_app(settings: Settings | None = None, start_background: bool = True) -> FastAPI` — lifespan에서 DB 초기화, 소스별 루프(`interval_sec ± jitter_sec`), `process_pending` 루프(300초), `run_bot` 태스크 시작. 종료 시 취소.
  - `post_json(post: Post, cfg: AppConfig) -> dict` (pipeline.py) — 키: `id, company, source, title, title_ko, summary, url(https만, 아니면 null), published_at(ISO), precision, detected_at, summary_status, ask_prompt`

- [ ] **Step 1: 실패하는 테스트 작성** (collect·summarizer·telegram은 가짜로 대체, 실제 SQLite 사용)

```python
async def test_first_run_stores_without_notifying(ctx, src_openai, fake_collect_items_3):
    await run_source(ctx, src_openai)
    assert ctx.tg.sent == [] and len(list_posts(ctx.conn)) == 3

async def test_new_item_on_second_run_is_summarized_and_sent(ctx, src_openai):
    await run_source(ctx, src_openai)              # 첫 실행 3건
    add_fake_item(hours_ago=0)
    await run_source(ctx, src_openai)
    assert len(ctx.tg.sent) == 1 and "•" in ctx.tg.sent[0].text

async def test_summary_failure_sends_title_then_edits_later(ctx, src_openai):
    # 두 번째 실행에서 summarizer가 SummaryError 2회 → 원제 메시지 발송, summary_status pending
    # process_pending에서 summarizer 성공 → tg.edit 1회, 메시지에 요약 포함
    ...

async def test_restart_between_insert_and_notify_sends_once(ctx, src_openai):
    # deliver 직전에 예외로 중단시킨 뒤, 같은 DB로 새 ctx를 만들어 process_pending 2회 호출
    assert total_sent == 1

async def test_collect_exception_records_failure_and_alerts_after_threshold(ctx, src_xai):
    # collect가 2회 예외 → down 경고 1통

async def test_paused_summary_alerts_once(ctx, src_openai):
    # SummaryPaused("budget") 상태에서 새 글 2건 → "요약 중단됨: 월 예산 초과" 1통 + 원제 알림 2통

def test_broker_limits_per_ip_and_total():
    b = EventBroker(max_total=4, max_per_ip=3)
    for _ in range(3): b.subscribe("1.1.1.1")
    with pytest.raises(TooManyConnections): b.subscribe("1.1.1.1")
    b.subscribe("2.2.2.2")
    with pytest.raises(TooManyConnections): b.subscribe("3.3.3.3")
```

- [ ] **Step 2: 실패 확인** → FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — `pytest -v` 전체 PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: 수집-요약-알림 파이프라인과 스케줄러"`

---

### Task 11: 읽기 전용 웹 API + SSE

**Files:**
- Create: `app/web.py`
- Modify: `app/main.py` (라우터 연결, 정적 파일 마운트)
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: `db.list_posts`, `db.stats`, `db.all_source_status`, `post_json`, `EventBroker`, `Summarizer.paused_reason`
- Produces (전부 GET만):
  - `/` → `templates/index.html`
  - `/robots.txt` → `User-agent: *\nDisallow: /\n`
  - `/healthz` → `{"ok": true}` (DB `SELECT 1` 실패 시 503)
  - `/api/posts?limit=50&before=<id>&company=<회사>&q=<검색어>` → `{"posts":[post_json...], "stats": stats(...)}`, limit 최대 100
  - `/api/status` → `{"sources":[{"name","company","ok": consecutive_failures==0,"last_success_at"}], "summary_paused": bool}`. `last_error`, 비용, 키 정보는 포함하지 않음
  - `/api/stream` → `text/event-stream`, 이벤트 `post_added`·`post_updated`(data는 post_json), 15초마다 `: ping`. 한도 초과 시 429. IP는 `X-Forwarded-For` 첫 값, 없으면 client host
  - 모든 응답에 미들웨어로 `X-Robots-Tag: noindex`

- [ ] **Step 1: 실패하는 테스트 작성** (`create_app(start_background=False)` + TestClient, 시드 데이터)

```python
def test_only_get_routes_exist(client):
    for route in client.app.routes:
        methods = getattr(route, "methods", {"GET"})
        assert methods <= {"GET", "HEAD"}, route.path

def test_robots_and_noindex(client):
    r = client.get("/robots.txt")
    assert r.text == "User-agent: *\nDisallow: /\n" and r.headers["x-robots-tag"] == "noindex"

def test_posts_api_shape_and_paging(client, seed_60_posts):
    j = client.get("/api/posts").json()
    assert len(j["posts"]) == 50 and "ask_prompt" in j["posts"][0]
    nxt = client.get(f"/api/posts?before={j['posts'][-1]['id']}").json()
    assert len(nxt["posts"]) == 10
    assert set(j["stats"]["per_company_week"]) == {"OpenAI","Google","xAI","Anthropic"}

def test_status_hides_error_text(client, failing_source_status):
    body = client.get("/api/status").text
    assert "403 Forbidden secret detail" not in body and '"ok":false' in body.replace(" ", "")

def test_posts_api_drops_non_https_url(client, seed_post_with_js_url):
    assert client.get("/api/posts").json()["posts"][0]["url"] is None
```

- [ ] **Step 2: 실패 확인** → FAIL
- [ ] **Step 3: 구현** (`StreamingResponse`, 연결 종료 시 `unsubscribe`)
- [ ] **Step 4: 통과 확인** → PASS
- [ ] **Step 5: 커밋** — `git commit -m "feat: 읽기 전용 웹 API와 SSE"`

---

### Task 12: 대시보드 UI (시안 A)

**Files:**
- Create: `app/templates/index.html`, `app/static/app.js`, `app/static/app.css`
- Test: `tests/test_ui.py` (Playwright, `pytest -m ui`)

**Interfaces:**
- Consumes: `/api/posts`, `/api/status`, `/api/stream`의 JSON 형식(Task 11)
- 고정 요소 id(테스트가 의존): `#m-today`, `#m-week`, `#m-top`, `#m-last`, `#company-counts`, `#chips`(버튼 `data-company="all|OpenAI|Google|xAI|Anthropic"`), `#q`, `#feed`, 카드 `article.post#p-{id}`, 카드 안 `.ask` 버튼, `#status`, `#paused-banner`
- 동작(spec §6.7):
  - 상단 숫자 카드 4개, 아래 한 줄 `OpenAI 8 · Google 9 · xAI 0 · Anthropic 2`
  - 날짜별 그룹(KST), 카드: 회사 색 점, 회사명, `12/2 17:00 KST` 또는 `날짜만 공개`, 번역 제목(없으면 원제), 원제, 요약 3줄(없으면 `요약 중…`, failed면 생략), `원문 보기`, `Claude에게 물어보기`
  - `.ask` 클릭 → `navigator.clipboard.writeText(post.ask_prompt)` → 버튼 글자 `복사됨` 1.5초 후 복귀, 클립보드 실패 시 프롬프트를 선택 가능한 textarea로 펼침
  - 마지막 방문 이후 글에 `새 글` 배지(localStorage `lastVisit`, try/catch)
  - SSE `post_added`는 맨 위 삽입, `post_updated`는 해당 카드 교체, `EventSource` 끊기면 브라우저 자동 재연결에 맡김
  - 무한 스크롤: 마지막 카드 IntersectionObserver → `before=<마지막 id>`
  - 회사 필터·검색은 서버 쿼리(`company`, `q`), 필터 선택은 localStorage에 기억
  - `#status`: 소스별 초록·빨강 점과 마지막 성공 시각, `summary_paused`면 `#paused-banner`에 `요약이 잠시 멈춰 있어. 제목만 원문으로 보여줄게.`
  - 모든 외부 문자열은 `textContent`로 넣고, 링크는 `https://`일 때만 붙임
  - "Claude에서 바로 열기" 링크: claude.ai의 질문 미리 채우기 URL이 공식 문서로 확인될 때만 추가, 확인 안 되면 넣지 않음
  - 모바일 우선, 360px 폭에서 가로 스크롤 없음

- [ ] **Step 1: 실패하는 UI 테스트 작성**

```python
@pytest.mark.ui
def test_dashboard_renders_and_copies(live_server_with_seed, page):
    page.goto(live_server_with_seed)
    page.wait_for_selector("article.post")
    assert page.locator("#company-counts").inner_text().startswith("OpenAI")
    page.locator("article.post .ask").first.click()
    assert page.locator("article.post .ask").first.inner_text() == "복사됨"

@pytest.mark.ui
def test_sse_inserts_new_card(live_server_with_seed, page, publish_post_added):
    page.goto(live_server_with_seed); page.wait_for_selector("article.post")
    n = page.locator("article.post").count()
    publish_post_added()
    page.wait_for_function(f"document.querySelectorAll('article.post').length > {n}")

@pytest.mark.ui
def test_no_horizontal_scroll_on_phone(live_server_with_seed, browser):
    p = browser.new_page(viewport={"width": 360, "height": 780}); p.goto(live_server_with_seed)
    assert p.evaluate("document.documentElement.scrollWidth <= 360")
```

- [ ] **Step 2: 실패 확인** — `pytest -m ui -v` → FAIL
- [ ] **Step 3: 구현** (빌드 도구 없는 순수 HTML/JS/CSS)
- [ ] **Step 4: 통과 확인** — `pytest -m ui -v` PASS, 그리고 `uvicorn app.main:create_app --factory` 로컬 실행 후 폰 크기 화면에서 직접 확인
- [ ] **Step 5: 커밋** — `git commit -m "feat: 대시보드 UI"`

---

### Task 13: 배포 (Docker, Caddy, README)

**Files:**
- Create: `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `deploy/Caddyfile.snippet`, `README.md`

**Interfaces:**
- Consumes: `app.main:create_app`
- 정해진 값:
  - `Dockerfile`: `python:3.12-slim` 기반, `pip install .`, `playwright install --with-deps chromium`, `CMD ["uvicorn","app.main:create_app","--factory","--host","0.0.0.0","--port","8090"]`
  - `docker-compose.yml`: 서비스명 `ai-monitor`, `env_file: .env`, `volumes: ["./data:/app/data"]`, `cpus: 0.5`, `mem_limit: 768m`, `restart: unless-stopped`, healthcheck `/healthz` 60초 간격. 포트는 기본 `"127.0.0.1:8090:8090"`(호스트 Caddy용). Caddy가 컨테이너일 때 쓸 external network 설정은 주석으로 같이 둔다.
  - `deploy/Caddyfile.snippet`: spec §6.10 블록 그대로(`flush_interval -1` 포함)
  - `README.md`: spec §6.10 사전 작업 4개 + 아래 배포 절차 + `.env` 항목 설명 + 프롬프트 문구 바꾸는 법(`config.yaml`의 `ask_prompt`)

- [ ] **Step 1: compose 문법 확인** — Run: `docker compose config` / Expected: 오류 없이 설정 출력, `cpus: 0.5`·`mem_limit`·`127.0.0.1:8090` 포함
- [ ] **Step 2: 이미지 빌드** — Run: `docker build --platform linux/arm64 -t ai-monitor .` (ARM 서버에서 직접 빌드해도 됨) / Expected: 성공
- [ ] **Step 3: 서버 배포 (README에 적을 절차를 실제로 수행)**
  1. `docker ps | grep -i caddy`, `systemctl status caddy`로 Caddy 형태 확인 → 맞는 쪽으로 compose 포트/네트워크 설정
  2. `git clone` → `.env` 작성 → `docker compose up -d --build`
  3. Caddyfile에 스니펫 추가 → `caddy validate --config <Caddyfile>` → reload. 기존 flight-friend 블록은 수정 금지
  4. Expected: `curl -sI https://ai.flight-friend.com` → 200, `x-robots-tag: noindex`. `curl -s https://ai.flight-friend.com/healthz` → `{"ok":true}`
  5. 첫 실행 후 텔레그램 알림 0통(첫 수집 무알림), 대시보드에 최근 10일 글과 요약 표시 확인
  6. 다음 새 글 알림이 오면 `Claude 질문` 버튼을 눌러 `<pre>` 프롬프트가 오는지, `대시보드` 버튼이 해당 카드로 이동하는지 확인
- [ ] **Step 4: 커밋** — `git commit -m "chore: Docker, Caddy 배포 설정과 README"`
