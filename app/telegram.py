import asyncio
import html
import logging
from datetime import datetime

import httpx

from app.config import AppConfig
from app.db import KST, get_post
from app.models import Post
from app.prompt import render_ask_prompt

log = logging.getLogger(__name__)

MAX_LEN = 4096
RETRY_DELAYS = (1, 2, 4)
MAX_RETRY_AFTER = 30
ELLIPSIS = "…"


class TelegramError(Exception):
    pass


def format_kst_short(dt: datetime, precision: str) -> str:
    k = dt.astimezone(KST)
    base = f"{k.month}/{k.day}"
    return base if precision == "date" else f"{base} {k:%H:%M}"


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def _shorten(s: str, excess: int) -> str:
    """Drop raw characters until the escaped length shrinks by at least `excess`, then add an ellipsis."""
    if s == ELLIPSIS:
        return s
    need = excess + 1  # the ellipsis itself takes one character
    cut = len(s)
    while cut > 0 and need > 0:
        cut -= 1
        need -= len(_esc(s[cut]))
    return s[:cut].rstrip() + ELLIPSIS


def _render(post: Post, title: str, lines: list[str] | None) -> str:
    head = f"<b>[{_esc(post.company)}]</b> {_esc(title)}"
    if lines:
        body = [f"• {_esc(ln)}" for ln in lines]
    elif post.summary_status in ("skipped", "failed"):
        body = []  # 요약이 오지 않을 글: "준비 중" 문구 생략
    else:
        body = ["(요약 준비 중)"]
    foot = format_kst_short(post.published_at, post.precision)
    if post.url and post.url.startswith("https://"):
        foot += f' · <a href="{html.escape(post.url, quote=True)}">원문 보기</a>'
    return "\n".join([head, *body, foot])


def format_post_message(post: Post) -> str:
    lines = list(post.summary) if post.summary else None
    title = (post.title_ko or post.title) if lines else post.title
    # Truncate raw text before escaping so tags/entities are never cut.
    while True:
        msg = _render(post, title, lines)
        excess = len(msg) - MAX_LEN
        if excess <= 0:
            return msg
        if lines and max(lines, key=len) != ELLIPSIS:
            i = max(range(len(lines)), key=lambda k: len(lines[k]))
            lines[i] = _shorten(lines[i], excess)
        elif title != ELLIPSIS:
            title = _shorten(title, excess)
        else:
            return msg[:MAX_LEN]  # unreachable in practice (only an enormous URL)


def post_keyboard(post_id: int, base_url: str) -> dict:
    return {"inline_keyboard": [[
        {"text": "Claude 질문", "callback_data": f"ask:{post_id}"},
        {"text": "대시보드", "url": f"{base_url}/#p-{post_id}"},
    ]]}


def format_burst_message(company: str, source: str, count: int) -> str:
    return (f"{company}({source}) 피드에서 새 글 {count}건이 한꺼번에 잡혔어. "
            "사이트 개편일 수 있으니 대시보드에서 확인해줘")


class TelegramClient:
    def __init__(self, token: str, chat_id: int, http: httpx.AsyncClient, sleep=None):
        self._base = f"https://api.telegram.org/bot{token}"
        self.chat_id = chat_id
        self._http = http
        self._sleep = sleep or asyncio.sleep

    async def _call(self, method: str, payload: dict, timeout: float | None = None):
        kwargs = {"timeout": timeout} if timeout else {}
        last = "unknown error"
        for attempt in range(len(RETRY_DELAYS) + 1):
            delay = RETRY_DELAYS[attempt] if attempt < len(RETRY_DELAYS) else None
            try:
                resp = await self._http.post(f"{self._base}/{method}", json=payload, **kwargs)
            except httpx.TransportError as e:
                last = f"network error: {type(e).__name__}"
            else:
                try:
                    data = resp.json()
                except ValueError:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                desc = data.get("description") or f"HTTP {resp.status_code}"
                if resp.status_code == 200 and data.get("ok"):
                    return data.get("result")
                last = f"{method}: {desc}"
                if resp.status_code == 429:
                    ra = (data.get("parameters") or {}).get("retry_after")
                    if isinstance(ra, (int, float)) and ra > 0:
                        delay = min(ra, MAX_RETRY_AFTER)
                elif resp.status_code < 500:
                    raise TelegramError(last)
            if attempt < len(RETRY_DELAYS):
                await self._sleep(delay)
        raise TelegramError(last)

    async def send(self, text: str, keyboard: dict | None = None) -> int:
        payload = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                   "disable_web_page_preview": True}
        if keyboard:
            payload["reply_markup"] = keyboard
        result = await self._call("sendMessage", payload)
        return result["message_id"]

    async def edit(self, message_id: int, text: str, keyboard: dict | None = None) -> None:
        payload = {"chat_id": self.chat_id, "message_id": message_id, "text": text,
                   "parse_mode": "HTML", "disable_web_page_preview": True}
        if keyboard:
            payload["reply_markup"] = keyboard
        try:
            await self._call("editMessageText", payload)
        except TelegramError as e:
            if "message is not modified" not in str(e):
                raise

    async def get_updates(self, offset: int, timeout: int = 50) -> list[dict]:
        result = await self._call("getUpdates", {"offset": offset, "timeout": timeout},
                                  timeout=timeout + 10)
        return result or []

    async def answer_callback(self, callback_id: str) -> None:
        await self._call("answerCallbackQuery", {"callback_query_id": callback_id})


def _pre_message(prompt: str) -> str:
    while True:
        msg = f"<pre>{_esc(prompt)}</pre>"
        excess = len(msg) - MAX_LEN
        if excess <= 0:
            return msg
        prompt = _shorten(prompt, excess)


async def handle_update(tg, conn, cfg: AppConfig, update: dict) -> None:
    cb = update.get("callback_query")
    if not cb:
        return
    try:
        await tg.answer_callback(cb["id"])
    except TelegramError as e:  # 재시작 중 눌린 버튼 등("query is too old")
        log.warning("answer_callback failed: %s", e)
    chat = (cb.get("message") or {}).get("chat") or {}
    if chat.get("id") != tg.chat_id:
        return
    data = cb.get("data") or ""
    if not data.startswith("ask:"):
        return
    try:
        post_id = int(data[4:])
    except ValueError:
        return
    post = get_post(conn, post_id)
    if post is None:
        await tg.send("글을 찾을 수 없어")
        return
    await tg.send(_pre_message(render_ask_prompt(post, cfg.ask_prompt)))


async def run_bot(tg: TelegramClient, conn, cfg: AppConfig) -> None:
    offset = 0
    while True:
        try:
            for update in await tg.get_updates(offset):
                offset = update["update_id"] + 1
                try:
                    await handle_update(tg, conn, cfg, update)
                except Exception:
                    log.exception("telegram update failed")
        except Exception:
            log.exception("telegram polling failed")
            await asyncio.sleep(5)
