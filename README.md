# ai-announce-monitor

OpenAI, Anthropic, Google DeepMind(Gemini 포함), xAI(Grok)의 공식 발표를 주기적으로 수집해 새 글이 올라오면 Claude(Haiku)로 3줄 요약을 만들고 텔레그램으로 알려주는 개인용 모니터입니다. 조회 전용 대시보드(SSE 실시간 갱신)와 `Claude 질문` 버튼(분석용 프롬프트 전달)을 제공하며, 검색엔진에는 노출되지 않습니다(`robots.txt` Disallow, `X-Robots-Tag: noindex`).

## 사전 작업 (사용자)

1. **DNS**: `ai.flight-friend.com` A 레코드를 추가합니다(flight-friend와 같은 서버 IP).
2. **텔레그램 봇**: BotFather에서 새 봇을 만들어 토큰을 받습니다. 만든 봇에게 아무 메시지나 보낸 뒤 `https://api.telegram.org/bot<TOKEN>/getUpdates`를 열어 `message.chat.id` 값을 확인하면 그게 `TELEGRAM_CHAT_ID`입니다.
3. **Anthropic**: Console에서 크레딧을 충전하고 API 키를 발급합니다.
4. **GitHub**: 비공개 저장소를 만들고 이 코드를 올립니다(서버에서 `git pull`로 받습니다).

## 배포 (OCI ARM 서버)

1. Caddy 형태 확인:
   ```bash
   docker ps | grep -i caddy      # 컨테이너로 돌고 있는지
   systemctl status caddy         # 호스트에 설치돼 있는지
   ```
   - 호스트 Caddy: `docker-compose.yml` 기본값(`127.0.0.1:8090:8090`) 그대로 사용.
   - Docker Caddy: compose의 `ports:` 블록을 지우고 주석 처리된 `networks`/`caddy_net`(external) 부분을 풀어 Caddy와 같은 네트워크에 붙입니다. 스니펫의 주소는 `ai-monitor:8090`으로 바꿉니다.
2. 클론과 설정:
   ```bash
   git clone <비공개 저장소 URL> ai-announce-monitor && cd ai-announce-monitor
   cp .env.example .env && nano .env     # 값 채우기(아래 표)
   mkdir -p data && sudo chown 1000:1000 data   # 컨테이너 사용자(uid 1000)가 DB를 쓸 수 있게
   docker compose up -d --build
   ```
3. Caddyfile에 `deploy/Caddyfile.snippet` 블록을 **추가**합니다. 기존 flight-friend 블록은 수정하지 않습니다.
   ```bash
   caddy validate --config /etc/caddy/Caddyfile
   sudo systemctl reload caddy            # 컨테이너 Caddy면: docker exec <caddy> caddy reload --config /etc/caddy/Caddyfile
   ```

## 확인

- `curl -sI https://ai.flight-friend.com` → `200`, `x-robots-tag: noindex` 포함
- `curl -s https://ai.flight-friend.com/healthz` → `{"ok":true}`
- 첫 실행 후 텔레그램 알림은 **0통**이어야 합니다(첫 수집은 무알림). 대시보드에는 최근 10일 글과 요약이 보입니다.
- 이후 새 글 알림이 오면 `Claude 질문` 버튼으로 `<pre>` 프롬프트가 오는지, `대시보드` 버튼이 해당 카드로 이동하는지 확인합니다.

## 업데이트

```bash
git pull && docker compose up -d --build
```

## `.env` 항목

| 변수 | 설명 |
| --- | --- |
| `ANTHROPIC_API_KEY` | Anthropic API 키(요약용) |
| `TELEGRAM_BOT_TOKEN` | BotFather가 준 봇 토큰 |
| `TELEGRAM_CHAT_ID` | 알림을 받을 chat_id(이 채팅에만 응답) |
| `BASE_URL` | 대시보드 공개 주소(텔레그램 버튼 링크용), 기본 `https://ai.flight-friend.com` |
| `DB_PATH` | SQLite 경로, 기본 `data/monitor.db` |
| `CONFIG_PATH` | 설정 파일 경로, 기본 `config.yaml` |

## 질문 프롬프트 바꾸기

`config.yaml`의 `ask_prompt`를 수정한 뒤 `docker compose restart ai-monitor`(또는 `up -d --build`)로 다시 시작합니다.

## 운영 메모

- 월 예산: `config.yaml`의 `monthly_budget_usd`(기본 $2). 초과하면 요약 없이 원제 알림으로 대체됩니다.
- 로그: `docker compose logs -f ai-monitor` (json-file, 10MB x 3개 순환)
- 데이터: `./data/monitor.db`(SQLite). 백업 예:
  ```bash
  docker compose stop ai-monitor && cp data/monitor.db ~/monitor-$(date +%F).db && docker compose start ai-monitor
  # 또는 중단 없이: sqlite3 data/monitor.db ".backup 'backup.db'"
  ```
- 알려진 한계: xAI 파서는 라이브 페이지에 접근하지 못한 채(빌드 환경이 Cloudflare에 차단됨) 만들어졌습니다. 배포 후 대시보드 상태 줄에서 xai가 정상인지 확인하세요. 빨간색이면 파서의 셀렉터를 수정해야 합니다.

## 로컬 개발

```bash
uv venv --python 3.12 .venv
uv pip install -e '.[dev]'
.venv/bin/pytest -m "not ui"
```

UI 테스트는 Chromium이 필요합니다(`PLAYWRIGHT_CHROMIUM_EXECUTABLE`로 경로 지정 가능).

## Development workflow

This project uses [Superpowers](https://github.com/obra/superpowers) with Claude Code.
The plugin is enabled for the project in `.claude/settings.json`.

| Folder | Contents |
| --- | --- |
| `docs/superpowers/specs/` | Design docs (`YYYY-MM-DD-<topic>-design.md`) |
| `docs/superpowers/plans/` | Implementation plans (`YYYY-MM-DD-<feature-name>.md`) |
