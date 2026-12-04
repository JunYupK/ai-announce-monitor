# AI 발표 모니터 — 설계 문서

작성일: 2026-12-04 · 상태: 사용자 승인 대기 (v2: 로그인 제거, Caddy 확정)

## 1. 왜 만드나

주식시장이 AI 기업 발표에 크게 흔들린다. 2026-12-02에 OpenAI·Anthropic 등이 "양자내성암호(PQC) 전환 공동성명"을 냈고, 그 뒤 비트코인이 급락하고 IonQ 같은 양자 관련주가 급등했다. 이런 소식은 SNS 찌라시로 먼저 돌지만 확정되는 건 각 회사의 공식 발표다. SNS를 다 볼 수는 없으니 **주요 AI 기업 4곳의 공식 발표만이라도 빠르게 받아보는 것**이 목적이다. 시장 영향 판단은 사용자가 직접 하거나 Claude 채팅에 따로 물어본다.

대상 회사: OpenAI, Google(Gemini·DeepMind), xAI(Grok), Anthropic

## 2. 목표 / 비목표 / 반목표

**목표**
- 새 공식 발표를 **5분 안팎**에 감지한다.
- 텔레그램으로 알린다: 회사, 한국어 번역 제목, 3줄 요약, 원문 링크.
- 웹 대시보드(`https://ai.flight-friend.com`)에서 쌓인 발표를 한눈에 보고, 새 글은 새로고침 없이 반영한다.
- 글마다 "Claude에게 물어볼 프롬프트"를 만들어 바로 복사할 수 있게 한다. 대시보드와 텔레그램 둘 다 지원한다.

**비목표**
- 시장 영향, 관련 종목 판단(사용자가 직접 한다)
- SNS 모니터링
- 여러 사용자 지원(사용자는 본인 1명)
- 회사 추가는 이번 범위가 아니다. 다만 소스 목록은 설정 파일로 빼서 나중에 쉽게 늘릴 수 있게 한다.

**반목표 (기술적으로 돌아가도 이렇게 되면 실패)**
- **조용한 실패:** 소스 하나가 깨졌는데 아무도 모르는 상황. flight-friend V1에서 사일런트 실패로 고생한 전례가 있다.
- **알림 폭탄:** 사이트 개편으로 URL이 바뀌어 옛 글 수십 건이 "새 글"로 알림되는 상황.
- **요약이 의견을 담는 것:** "시장에 호재" 같은 문장이 요약에 들어가면 안 된다. 요약은 사실만 담는다.
- **flight-friend에 영향을 주는 것:** 같은 서버이므로 CPU와 메모리를 뺏으면 안 된다.

## 3. 제약

- 서버는 OCI 도쿄 ARM(aarch64)이고, flight-friend(FastAPI + PostgreSQL + React, crawl4ai 크롤링)와 같은 서버다. flight-friend 크롤링이 CPU를 100%까지 쓴 적이 있다.
- 도메인은 `flight-friend.com`이고, 서브도메인 `ai.flight-friend.com`을 새로 쓴다.
- Claude API는 Anthropic Console 선불 크레딧이다. 예전에 크레딧이 소진돼 Diagnosis Agent가 멈춘 적이 있다.
- 소스별 특성(2026-12-04에 실제로 확인함):

| 소스 | URL | 형식 | 게시 시각 정밀도 | 비고 |
|---|---|---|---|---|
| OpenAI | https://openai.com/news/rss.xml | RSS | 분 단위 | 피드가 큼(본문 포함, 약 870KB). 고객 사례가 많이 섞여 있다 |
| Gemini 블로그 | https://blog.google/products/gemini/rss/ | RSS | 분 단위 | Gemini 섹션이지만 Google 일반 글도 섞여 있다 |
| DeepMind | https://deepmind.google/blog/rss.xml | RSS | 초 단위 | 같은 모델 발표가 Gemini 블로그와 날짜가 다르게 중복될 수 있다 |
| Anthropic | https://www.anthropic.com/news | HTML | **날짜만** | RSS가 없다 |
| xAI | https://x.ai/news | HTML(JS 렌더링 추정) | **날짜만** | 단순 fetch로는 링크가 안 잡혔다. 헤드리스 브라우저가 필요할 수 있다 |

## 4. 검토한 방식

| 방식 | 내용 | 결과 |
|---|---|---|
| A. 서버 + Claude API 요약 | 서버가 감지하고, Haiku 5.5로 번역과 3줄 요약을 만든 뒤 텔레그램과 웹으로 보낸다 | **채택** |
| B. 서버만, LLM 없이 | 원제만 보내고 비용은 0이다 | 번역·요약이 핵심 요구라 탈락. 다만 API가 실패할 때 이 방식으로 자동 전환한다(§6.4) |
| C. 서버 감지 + Claude 예약 작업 요약 | 지금 쓰던 방식을 섞는다 | 예약 작업 환경에서 서버 DB로 데이터를 보내기 어렵고, 웹이 두 군데로 쪼개져서 탈락 |

이전에 임시로 쓰던 Claude 예약 작업은 2026-12-04에 비활성화했다(삭제는 안 함).

**예상 API 비용** (Haiku 5.5: 입력 $0.10/MTok, 출력 $0.50/MTok, 프롬프트 100K 토큰 이하 기준)
- 실측 발표량은 16일 동안 26건(하루 약 1.6건)이다. 넉넉히 하루 10건, 월 300건으로 잡는다.
- 원문을 읽고 3줄 요약하면 글당 약 5,000토큰 입력, 약 300토큰 출력이 든다. 월 약 $0.20이다.

## 5. 사용자가 정한 것

- 감지 주기는 약 5분.
- 텔레그램에는 번역 제목, 3줄 요약, 원문 링크를 보낸다. 3줄 요약은 API 한 번 호출로 만들어서 텔레그램과 웹에 같이 쓴다.
- 대시보드는 시안 A(타임라인 피드)로 한다. 상단에 숫자 카드, 그 아래 최신순 카드 피드가 온다.
- 글마다 "Claude에게 물어보기" 프롬프트를 만들고 복사할 수 있게 한다. 예시 형식은 이렇다.
```
Anthropic이 2026-12-02에 공식 발표를 냈어.

제목: 양자내성암호(PQC) 전환 공동성명
(원제: Joint statement on transition to post-quantum cryptography)
요약:
- 빅테크 8곳 공동 서명
- NIST PQC 알고리즘 채택 지지
- 구체적 시한은 없음
원문: https://www.anthropic.com/news/joint-statement-post-quantum-cryptography

이게 시장에 영향이 있을까? 관련 종목이나 섹터가 있으면 알려줘.
```
- 시장 영향 판단 기능은 넣지 않는다.
- 배포는 본인 OCI 서버, 주소는 `ai.flight-friend.com`.

## 6. 설계 (Claude가 정한 부분 포함, 각 항목에 이유를 적음)

### 6.1 구성

```
┌──────────── app 컨테이너 (Python, 프로세스 1개) ─────────────┐
│  scheduler ─▶ collectors(5개) ─▶ dedup ─▶ posts(SQLite)     │
│                                      │                      │
│                                      ▼                      │
│                       summarizer (Claude Haiku 5.5)         │
│                                      │                      │
│                     ┌────────────────┴──────────┐           │
│                     ▼                           ▼           │
│           telegram notifier            SSE broadcast        │
│           + bot long-polling           ─▶ 대시보드          │
│  FastAPI: 대시보드 HTML, /api/posts, /api/stream (읽기 전용) │
└─────────────────────────────────────────────────────────────┘
          ▲ 리버스 프록시(HTTPS) ─ ai.flight-friend.com
```

- 컨테이너는 하나, 프로세스도 하나(FastAPI + asyncio 백그라운드 작업)로 한다. 하루 몇 건 처리하는 서비스라서 워커를 나눌 이유가 없다.
- 저장소는 이 서비스 전용 SQLite다(볼륨 `./data`). flight-friend의 PostgreSQL과 분리해서 장애가 서로 번지지 않게 한다.
- 프런트엔드는 서버가 렌더링하는 HTML에 순수 JS를 쓴다. React 빌드 없이 파일 하나로 끝나는 규모다.
- 리소스 상한은 `cpus: 0.5`, `mem_limit: 768m`이다(Playwright 크로미움 기준). flight-friend 보호가 목적이다.

### 6.2 수집

- 주기: RSS 3곳과 Anthropic은 5분마다, xAI는 15분마다(헤드리스 브라우저가 무거워서). 각 주기에 ±30초 지터를 준다.
- 요청할 때 브라우저와 비슷한 User-Agent를 쓰고, 타임아웃은 20초다. 조건부 요청(ETag/Last-Modified)은 소스가 지원하면 쓴다.
- Anthropic은 HTML에서 목록을 파싱한다. 만들기 전에 사이트맵(`/sitemap.xml`)이나 페이지에 들어 있는 JSON 데이터에 정확한 시각이 있는지 먼저 확인하고, 있으면 그걸 쓴다.
- xAI는 먼저 일반 HTTP로 시도한다. 링크와 날짜를 못 뽑으면 Playwright(크로미움, 헤드리스)로 렌더링한 뒤 파싱한다.
- **중복 제거 키**는 `source + 정규화한 URL`이다(쿼리스트링과 프래그먼트 제거, 끝 슬래시 제거, 소문자). URL이 없으면 `source + 정규화한 제목`을 쓴다.
- 같은 발표가 여러 회사에 올라온 경우(PQC 공동성명이 OpenAI와 Anthropic 양쪽에 올라온 것처럼)는 별개 글로 본다. 회사별 피드로 보는 게 맞아서다.
- 게시 시각은 `published_at`(UTC)와 `published_precision`(`time` 또는 `date`)으로 저장한다. 날짜만 있으면 화면에 "날짜만 공개"로 표시한다.

### 6.3 알림 폭탄 방지 (반목표 대응)

- **첫 실행:** 소스별 첫 수집에서 나온 글은 전부 "이미 본 글"로 저장하고 알림은 보내지 않는다. 대시보드 초기 데이터가 필요하니 최근 10일치는 요약까지 만들어서 저장한다.
- **신선도 가드:** DB에는 없지만 게시일이 3일보다 오래된 글은 저장만 하고 알리지 않는다.
- **이상 감지:** 한 소스가 한 번 수집에서 새 글을 8건 넘게 내면 개별 알림 대신 "OpenAI 피드에서 새 글 N건이 한꺼번에 잡혔어. 사이트 개편일 수 있으니 대시보드에서 확인해줘" 한 통만 보낸다.

### 6.4 요약

- 순서: 새 글을 감지하면 원문 HTML을 가져와 본문을 추출하고(최대 20,000자), Claude를 한 번 호출한다.
- 모델은 `claude-haiku-5-5`이고, 응답은 JSON 형식으로 받는다.
```json
{"title_ko": "…", "summary": ["…", "…", "…"]}
```
- 요약 규칙(시스템 프롬프트에 넣음):
  - 한국어로 쓴다. 제품명과 회사명은 영어 그대로 둔다.
  - 한 줄은 60자 안팎으로 쓴다.
  - 원문에 있는 사실만 쓴다. 시장 영향, 평가, 추측은 쓰지 않는다.
- RSS 요약문만 있고 본문 추출에 실패하면 RSS 요약문으로 요약한다.
- 실패 처리:
  - 즉시 1회 재시도한다.
  - 그래도 실패하면 원제와 링크만으로 먼저 알리고, `summary_status=pending`으로 둔다.
  - 이후 수집 주기마다 최대 5회 다시 시도한다. 성공하면 대시보드를 갱신하고, 텔레그램 메시지도 수정(editMessageText)해서 요약을 채운다.
- 비용 가드:
  - 월간 토큰 사용량을 DB에 쌓는다.
  - 설정한 월 예산(기본 $2)을 넘으면 요약을 멈추고 B 방식(원제만)으로 동작한다.
  - 크레딧 부족 오류(HTTP 400 credit, 402 계열)가 나도 같은 처리를 한다.
  - 대시보드 상단에 "요약 중단됨: 이유"를 표시하고, 텔레그램으로 한 번 알린다.

### 6.5 텔레그램

- flight-friend와 섞이지 않도록 전용 봇을 새로 만든다(BotFather). 설정에 지정한 `chat_id`에만 응답한다.
- 메시지는 글 하나당 한 통, HTML parse mode로 보낸다.
```
<b>[Anthropic]</b> 양자내성암호(PQC) 전환 공동성명
• 빅테크 8곳 공동 서명
• NIST PQC 알고리즘 채택 지지
• 구체적 시한은 없음
12/2 · 원문 보기(링크)
```
- 인라인 버튼은 두 개다.
  - `Claude 질문`: callback을 받으면 봇이 §5의 프롬프트를 `<pre>` 블록으로 보낸다. 모바일에서 탭 한 번으로 복사된다.
  - `대시보드`: 해당 글 카드로 가는 URL 버튼(`/#p-<id>`).
- 알림은 24시간 보낸다. 미국 장이 한국 밤 시간이라 무음 시간대를 두지 않는다. 필요하면 텔레그램 쪽 알림 설정으로 조절한다.
- 버튼 응답은 롱 폴링(getUpdates)으로 받는다. 웹훅이 아니라서 별도 공개 엔드포인트가 필요 없다.
- 발송 실패(네트워크, 429)는 지수 백오프로 재시도한다. `notified_at`이 비어 있는 글은 다음 주기에 다시 보낸다(최대 24시간).

### 6.6 상태 감시 (조용한 실패 방지)

- 소스별로 `last_success_at`, `consecutive_failures`, `last_error`, `last_item_count`를 기록한다.
- 다음 경우를 실패로 본다: HTTP 오류, 파싱 예외, **파싱 결과 0건**(구조가 바뀐 경우).
- 연속 실패가 30분 이상(5분 소스는 6회, xAI는 2회)이면 텔레그램 경고를 한 번 보내고, 복구되면 복구 알림을 한 번 보낸다.
- 대시보드 하단에 소스별 상태 줄(초록·빨강, 마지막 성공 시각)을 표시한다.
- `/healthz` 엔드포인트는 프로세스와 DB 상태만 확인한다. Docker healthcheck에 쓴다.

### 6.7 대시보드 (시안 A)

- 상단 숫자 카드 4개: 오늘, 이번 주, 가장 활발한 회사, 마지막 확인 시각.
- 바로 아래 한 줄에 회사별 이번 주 발표 수를 보여준다(`OpenAI 8 · Google 9 · xAI 0 · Anthropic 2`).
- 필터는 회사 칩(전체, 4개 회사)과 제목·요약 검색이다. 선택한 필터는 localStorage에 기억한다.
- 피드 카드는 최신순이고, 날짜별로 묶는다(KST 기준). 카드 구성:
  - 회사 색 점과 회사명
  - 게시 시각(KST) 또는 "날짜만 공개"
  - 번역 제목과 원제
  - 3줄 요약. 아직 없으면 "요약 중…"
  - 원문 링크
  - **"Claude에게 물어보기"** 버튼: 프롬프트를 클립보드에 복사하고 "복사됨"을 1.5초 표시한다.
  - 마지막 방문 이후 들어온 글에는 `새 글` 배지(localStorage에 마지막 방문 시각 저장)
- 실시간 반영은 SSE(`/api/stream`)로 한다. 새 글이 오면 맨 위에 끼워 넣고, 요약이 완성되면 해당 카드를 갱신한다. 연결이 끊기면 자동 재연결한다.
- 처음에 50개를 보여주고, 스크롤하면 50개씩 더 불러온다.
- 모바일 우선으로 만든다(텔레그램 알림에서 폰으로 열어보는 흐름).
- "Claude에서 바로 열기" 링크(질문이 채워진 채로 열리는 URL)는 claude.ai가 공식으로 지원하는 경우에만 넣는다. 확인이 안 되면 복사 버튼만 둔다.

### 6.8 프롬프트 템플릿

- `config.yaml`의 `ask_prompt` 템플릿으로 관리한다. 변수는 `{company}`, `{date}`, `{title_ko}`, `{title}`, `{summary_lines}`, `{url}`이다.
- 마지막 질문 문장은 사용자가 설정 파일에서 바꿀 수 있다(예: 보유 종목을 넣는 식).
- 대시보드와 텔레그램 봇이 같은 함수로 프롬프트를 만든다.

### 6.9 접근·보안 (사용자 결정: 로그인 없음)

- 대시보드는 로그인 없이 공개한다. `ai.flight-friend.com`에 접속하면 바로 보인다. 보여주는 내용이 전부 각 회사가 공개한 발표라서 숨길 정보가 없다.
- 공개 대신 다음을 지킨다.
  - **읽기 전용:** 공개 엔드포인트는 조회(`/`, `/api/posts`, `/api/stream`, `/api/status`, `/healthz`)만 둔다. 수집, 요약, API 호출, 알림 발송을 외부 요청으로 일으킬 수 있는 경로는 만들지 않는다. 남이 Claude API 비용을 쓰게 만들 방법이 없어야 한다.
  - **검색엔진 노출 차단:** `robots.txt`에 `Disallow: /`를 넣고, `X-Robots-Tag: noindex` 헤더를 붙인다.
  - **SSE 남용 방지:** 동시 SSE 연결을 전체 50개, IP당 3개로 제한한다.
  - **상태 정보:** `/api/status`에는 소스별 성공·실패와 시각만 내보낸다. 오류 메시지 원문, API 키 상태, 비용은 노출하지 않는다. 비용과 상세 오류는 텔레그램 경고로만 보낸다.
- 비밀값(API 키, 봇 토큰)은 `.env`에 두고, git에는 `.env.example`만 올린다.
- 외부에서 가져온 제목과 요약은 화면에 넣을 때 항상 이스케이프한다. 원문 링크는 `https://`로 시작할 때만 링크로 만든다.
- 나중에 로그인이 필요해지면 Caddy `basic_auth` 한 줄로 막을 수 있다.

### 6.10 배포

- Docker Compose로 띄운다. 이미지는 `python:3.12-slim` 기반 arm64이고, Playwright 크로미움을 포함한다.
- 리버스 프록시는 서버에서 이미 쓰고 있는 **Caddy**(flight-friend 앞단)에 사이트 블록 하나를 추가한다. 인증서는 Caddy가 자동으로 받는다.
```
ai.flight-friend.com {
    encode gzip
    reverse_proxy <앱 주소> {
        flush_interval -1   # SSE가 버퍼링되지 않게
    }
}
```
  - Caddy가 호스트에 직접 설치돼 있으면 앱은 `127.0.0.1:8090`에만 바인딩하고, `<앱 주소>`는 `127.0.0.1:8090`으로 둔다.
  - Caddy가 Docker 컨테이너로 돌고 있으면 앱 컨테이너를 Caddy와 같은 Docker 네트워크(external network)에 붙이고, `<앱 주소>`는 `ai-monitor:8090`(서비스명)으로 둔다. 이때 호스트 포트는 열지 않는다.
  - 둘 중 어느 쪽인지는 구현 시작 전에 서버에서 확인한다(`docker ps | grep -i caddy`, `systemctl status caddy`).
  - 기존 flight-friend 사이트 블록은 건드리지 않는다. 블록을 추가한 뒤 `caddy validate`로 검사하고 reload한다.
- 사전 작업(사용자):
  1. DNS에 `ai.flight-friend.com` A 레코드 추가(flight-friend와 같은 서버 IP)
  2. BotFather로 새 봇을 만들고 토큰과 chat_id 확인
  3. Anthropic Console 크레딧 충전과 API 키 발급
  4. GitHub 비공개 저장소 생성(서버에서 `git pull`로 받음)
- 업데이트는 `git pull && docker compose up -d --build`로 한다.

### 6.11 데이터 모델 (SQLite)

- `posts`: id, source, company, url, url_key(UNIQUE), title, title_ko, summary_json, published_at, published_precision, detected_at, summary_status(pending/done/failed/skipped), summary_attempts, notified_at, telegram_message_id, rss_excerpt
- `source_status`: source(PK), last_run_at, last_success_at, consecutive_failures, last_error, last_item_count, alerted(bool)
- `api_usage`: month(PK), input_tokens, output_tokens, est_cost_usd
- 데이터는 전부 보관한다(연간 수천 건 수준).

### 6.12 테스트

- 소스별 파서는 저장해둔 실제 응답(fixture)으로 테스트한다.
- 중복 제거와 URL 정규화를 테스트한다.
- 알림 폭탄 가드(첫 실행, 신선도, 8건 초과)를 테스트한다.
- 요약 실패 후 대체 동작과 예산 초과를 테스트한다.
- 프롬프트 템플릿 렌더링을 테스트한다.
- Claude API와 텔레그램 API는 목(mock)으로 대체한다.

## 7. 구현 방식

- 구현은 사용자가 Claude Code에서 GitHub 저장소를 연결해 진행한다. 이 문서는 `docs/superpowers/specs/`에 넣어서 같이 커밋한다.
- 구현 중에 이 문서와 다르게 가야 할 이유가 생기면, 코드부터 바꾸지 말고 이 문서를 먼저 고친 뒤 진행한다.

## 8. 만드는 사람에게 맡기는 것

- 라이브러리 선택. 후보는 httpx, feedparser, trafilatura 또는 readability, selectolax, APScheduler 또는 asyncio 루프, python-telegram-bot 또는 직접 HTTP 호출이다.
- Anthropic·xAI 파서의 구체적인 셀렉터
- 시안 A 범위 안의 세부 시각 디자인(색, 타이포, 간격)
- 회사별 색상
- 코드 디렉터리 구조와 테스트 구성
