import json
import re
import warnings
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import anthropic

from app.config import AppConfig
from app.db import KST, add_usage, get_meta, month_cost, set_meta

with warnings.catch_warnings():  # urllib3 SOCKS 의존성 경고(PySocks 미설치)는 무관
    warnings.simplefilter("ignore")
    import trafilatura

SYSTEM_PROMPT = """너는 AI 기업의 공식 발표를 한국어로 정리한다.
규칙:
- 원문에 있는 사실만 쓴다. 시장 영향, 평가, 추측, 전망은 쓰지 않는다.
- 제품명과 회사명은 영어 그대로 둔다.
- title_ko: 원제를 자연스러운 한국어 제목으로 옮긴다.
- summary: 정확히 3줄. 각 줄은 60자 안팎의 명사형 문장.
- 출력은 JSON 하나만: {"title_ko": "...", "summary": ["...", "...", "..."]}"""

PAUSE_KEY = "summary_paused"


@dataclass
class SummaryResult:
    title_ko: str
    lines: list[str]
    input_tokens: int
    output_tokens: int


class SummaryError(Exception):
    pass


class SummaryPaused(Exception):
    def __init__(self, reason: Literal["budget", "credit"]):
        super().__init__(reason)
        self.reason = reason


def extract_article_text(html: str, max_chars: int) -> str:
    try:
        text = trafilatura.extract(html)
    except Exception:
        return ""
    return (text or "")[:max_chars]


_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n?(.*?)\n?```$", re.DOTALL)


def parse_summary_json(text: str) -> tuple[str, list[str]]:
    s = text.strip()
    m = _FENCE.match(s)
    if m:
        s = m.group(1).strip()
    try:
        data = json.loads(s)
    except ValueError as e:
        raise SummaryError(f"요약 JSON 파싱 실패: {e}") from e
    if not isinstance(data, dict):
        raise SummaryError("요약 JSON이 객체가 아님")
    title = data.get("title_ko")
    lines = data.get("summary")
    if not isinstance(title, str) or not title.strip():
        raise SummaryError("title_ko 누락")
    if (not isinstance(lines, list) or len(lines) != 3
            or not all(isinstance(x, str) and x.strip() for x in lines)):
        raise SummaryError("summary는 비어 있지 않은 문자열 정확히 3개여야 함")
    return title.strip(), [x.strip() for x in lines]


def estimate_cost(input_tokens: int, output_tokens: int, cfg: AppConfig) -> float:
    return (input_tokens * cfg.price_in_per_mtok + output_tokens * cfg.price_out_per_mtok) / 1_000_000


def _is_credit_error(e: anthropic.APIStatusError) -> bool:
    if e.status_code == 402:
        return True
    return (isinstance(e, (anthropic.BadRequestError, anthropic.PermissionDeniedError))
            and "credit" in str(e.message).lower())


class Summarizer:
    def __init__(self, client: anthropic.AsyncAnthropic | None, cfg: AppConfig, conn):
        self.client = client
        self.cfg = cfg
        self.conn = conn
        if get_meta(conn, PAUSE_KEY) == "credit":  # 재시작(키 교체·충전)으로 해제
            set_meta(conn, PAUSE_KEY, None)

    def paused_reason(self, now: datetime | None = None) -> str | None:
        """now를 주면 지난달의 예산 중단은 이미 풀린 것으로 본다(summarize가 새 달에 해제)."""
        v = get_meta(self.conn, PAUSE_KEY)
        if v is None:
            return None
        reason, _, month = v.partition(":")
        if now is not None and reason == "budget" and month != now.astimezone(KST).strftime("%Y-%m"):
            return None
        return reason

    def _pause(self, reason: Literal["budget", "credit"], month: str) -> SummaryPaused:
        set_meta(self.conn, PAUSE_KEY, f"budget:{month}" if reason == "budget" else "credit")
        return SummaryPaused(reason)

    async def summarize(self, title: str, text: str, now: datetime) -> SummaryResult:
        month = now.astimezone(KST).strftime("%Y-%m")
        v = get_meta(self.conn, PAUSE_KEY)
        if v == "credit":
            raise SummaryPaused("credit")
        if v is not None and v.startswith("budget:"):
            if v.split(":", 1)[1] == month:
                raise SummaryPaused("budget")
            set_meta(self.conn, PAUSE_KEY, None)  # 새 달: 자동 해제
        if self.client is None:
            raise self._pause("credit", month)
        if month_cost(self.conn, month) >= self.cfg.monthly_budget_usd:
            raise self._pause("budget", month)

        try:
            resp = await self.client.messages.create(
                model=self.cfg.model,
                max_tokens=600,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": f"원제: {title}\n\n본문:\n{text}"}],
                thinking={"type": "disabled"},
                output_config={"effort": "low"},
            )
        except anthropic.APIStatusError as e:
            if _is_credit_error(e):
                raise self._pause("credit", month) from e
            raise SummaryError(f"Claude API 오류: {e.status_code}") from e
        except anthropic.APIError as e:
            raise SummaryError(f"Claude API 오류: {type(e).__name__}") from e

        in_tok, out_tok = resp.usage.input_tokens, resp.usage.output_tokens
        add_usage(self.conn, month, in_tok, out_tok, estimate_cost(in_tok, out_tok, self.cfg))
        if resp.stop_reason in ("refusal", "max_tokens"):
            raise SummaryError(f"Claude 응답 중단: {resp.stop_reason}")
        reply = "".join(b.text for b in resp.content if b.type == "text")
        title_ko, lines = parse_summary_json(reply)
        return SummaryResult(title_ko, lines, in_tok, out_tok)
