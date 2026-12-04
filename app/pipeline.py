import html
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import httpx

from app.config import AppConfig, SourceConfig, Settings
from app.db import (
    bump_summary_attempt, get_meta, get_post, has_any_post, insert_post, mark_notified,
    posts_needing_notify, posts_needing_summary, set_meta, set_summary, skip_summary,
    url_key_exists,
)
from app.events import EventBroker
from app.guards import decide_notifications, should_backfill_summary
from app.health import record_result
from app.models import Post, RawItem
from app.prompt import render_ask_prompt
from app.sources import collect
from app.sources.http import fetch_text, looks_blocked
from app.summarizer import Summarizer, SummaryError, SummaryPaused, extract_article_text
from app.telegram import (
    TelegramClient, TelegramError, format_burst_message, format_post_message, post_keyboard,
)
from app.urlkey import make_url_key

log = logging.getLogger(__name__)

PAUSE_ALERTED_KEY = "summary_paused_alerted"
PAUSE_MESSAGES = {
    "budget": "요약 중단됨: 월 예산 초과",
    "credit": "요약 중단됨: API 크레딧 부족",
}


@dataclass
class Context:
    conn: object
    cfg: AppConfig
    settings: Settings
    http: httpx.AsyncClient
    summarizer: Summarizer
    tg: TelegramClient
    broker: EventBroker
    now: Callable[[], datetime]
    # 같은 글을 두 태스크(run_source·process_pending)가 동시에 처리하지 않게 한다
    delivering: set[int] = field(default_factory=set)
    summarizing: set[int] = field(default_factory=set)


def post_json(post: Post, cfg: AppConfig) -> dict:
    return {
        "id": post.id,
        "company": post.company,
        "source": post.source,
        "title": post.title,
        "title_ko": post.title_ko,
        "summary": post.summary,
        "url": post.url if post.url and post.url.startswith("https://") else None,
        "published_at": post.published_at.isoformat(),
        "precision": post.precision,
        "detected_at": post.detected_at.isoformat(),
        "summary_status": post.summary_status,
        "ask_prompt": render_ask_prompt(post, cfg.ask_prompt),
    }


async def _alert(ctx: Context, text: str) -> bool:
    """키보드 없는 운영 알림. 실패는 로그만 남긴다."""
    try:
        await ctx.tg.send(html.escape(text, quote=False))
    except TelegramError:
        log.exception("telegram alert failed")
        return False
    return True


async def _sync_pause_alert(ctx: Context, reason: str | None) -> None:
    """요약 중단 알림을 중단 사유당 한 번만 보낸다. 중단이 풀리면 다시 무장한다."""
    alerted = get_meta(ctx.conn, PAUSE_ALERTED_KEY)
    if reason is None:
        if alerted is not None:
            set_meta(ctx.conn, PAUSE_ALERTED_KEY, None)
        return
    if alerted == reason:
        return
    if await _alert(ctx, PAUSE_MESSAGES.get(reason, f"요약 중단됨: {reason}")):
        set_meta(ctx.conn, PAUSE_ALERTED_KEY, reason)


def _paused(ctx: Context) -> str | None:
    return ctx.summarizer.paused_reason(ctx.now())


async def run_source(ctx: Context, source: SourceConfig) -> None:
    now = ctx.now()
    try:
        items = await collect(source, ctx.http, now)
    except Exception as e:
        log.warning("collect %s failed: %s: %s", source.name, type(e).__name__, e)
        alert = record_result(ctx.conn, source, ok=False, item_count=0,
                              error=f"{type(e).__name__}: {e}", now=now)
        if alert:
            await _alert(ctx, alert.message)
        return
    alert = record_result(ctx.conn, source, ok=True, item_count=len(items), error=None, now=now)
    if alert:
        await _alert(ctx, alert.message)

    first_run = not has_any_post(ctx.conn, source.name)
    new_items: dict[str, RawItem] = {}
    for it in items:
        key = make_url_key(source.name, it.url, it.title)
        if key not in new_items and not url_key_exists(ctx.conn, key):
            new_items[key] = it
    if not new_items:
        return
    keys = {it: k for k, it in new_items.items()}

    decision = decide_notifications(
        list(new_items.values()), first_run=first_run, now=now,
        freshness_days=ctx.cfg.freshness_days, burst_threshold=ctx.cfg.burst_threshold)

    to_deliver: list[int] = []
    for it in decision.notify:
        pid = _store(ctx, it, keys[it], now, "pending", "pending")
        if pid is not None:
            to_deliver.append(pid)
    for it in decision.silent:
        backfill = should_backfill_summary(it, now, ctx.cfg.backfill_days)
        _store(ctx, it, keys[it], now, "pending" if backfill else "skipped", "skipped")

    if decision.burst_count > 0:
        await _alert(ctx, format_burst_message(source.company, source.name, decision.burst_count))
    for pid in to_deliver:
        await deliver(ctx, pid)


def _store(ctx: Context, it: RawItem, key: str, now: datetime,
           summary_status: str, notify_state: str) -> int | None:
    # 발송 전에 notify_state='pending'으로 커밋해 두면 재시작 후 process_pending이 보낸다
    pid = insert_post(ctx.conn, it, key, now, summary_status, notify_state)
    if pid is not None:
        ctx.broker.publish("post_added", post_json(get_post(ctx.conn, pid), ctx.cfg))
    return pid


async def deliver(ctx: Context, post_id: int) -> None:
    if post_id in ctx.delivering:
        return
    ctx.delivering.add(post_id)
    try:
        post = get_post(ctx.conn, post_id)
        if post is None or post.notify_state != "pending":
            return
        if post.summary_status == "pending":
            reason = _paused(ctx)
            if reason is None:
                await summarize_post(ctx, post_id)  # 실패해도 원제로 알린다
            else:
                await _sync_pause_alert(ctx, reason)
            post = get_post(ctx.conn, post_id)
        try:
            message_id = await ctx.tg.send(
                format_post_message(post), post_keyboard(post.id, ctx.settings.base_url))
        except TelegramError:
            log.exception("telegram send failed for post %s; will retry", post_id)
            return
        mark_notified(ctx.conn, post_id, message_id, ctx.now())
        if not post.summary:
            # 발송 중에 요약이 끝났다면 summarize_post는 메시지 ID가 없어 edit하지 못했다
            fresh = get_post(ctx.conn, post_id)
            if fresh is not None and fresh.summary_status == "done":
                try:
                    await ctx.tg.edit(message_id, format_post_message(fresh),
                                      post_keyboard(fresh.id, ctx.settings.base_url))
                except TelegramError:
                    log.exception("telegram edit failed for post %s", post_id)
    finally:
        ctx.delivering.discard(post_id)


async def _article_text(ctx: Context, post: Post) -> str:
    text = ""
    if post.url and post.url.startswith("https://"):
        try:
            html_text = await fetch_text(ctx.http, post.url)
            text = extract_article_text(html_text, ctx.cfg.article_max_chars)
            # 챌린지 페이지(200)에서 뽑은 "Just a moment…" 같은 글은 본문이 아니다
            if looks_blocked(text) or (not text and looks_blocked(html_text)):
                text = ""
        except Exception as e:
            log.warning("article fetch failed for post %s: %s: %s", post.id, type(e).__name__, e)
    return text or post.excerpt[:ctx.cfg.article_max_chars]


async def summarize_post(ctx: Context, post_id: int) -> bool:
    if post_id in ctx.summarizing:
        return False
    ctx.summarizing.add(post_id)
    try:
        return await _summarize_post(ctx, post_id)
    finally:
        ctx.summarizing.discard(post_id)


async def _summarize_post(ctx: Context, post_id: int) -> bool:
    post = get_post(ctx.conn, post_id)
    if post is None or post.summary_status != "pending":
        return False
    text = await _article_text(ctx, post)
    if not text:
        # 제목만으로 요약하면 사실을 지어낸다. 원제 알림으로 두고 재시도하지 않는다.
        log.info("no article text for post %s; skipping summary", post_id)
        skip_summary(ctx.conn, post_id)
        return False
    try:
        try:
            result = await ctx.summarizer.summarize(post.title, text, ctx.now())
        except SummaryError as e:
            log.warning("summary failed for post %s (%s); retrying once", post_id, e)
            result = await ctx.summarizer.summarize(post.title, text, ctx.now())
    except SummaryError as e:
        log.warning("summary failed again for post %s: %s", post_id, e)
        bump_summary_attempt(ctx.conn, post_id, ctx.cfg.summary_max_attempts)
        return False
    except SummaryPaused as e:
        await _sync_pause_alert(ctx, e.reason)
        return False

    set_summary(ctx.conn, post_id, result.title_ko, result.lines)
    await _sync_pause_alert(ctx, None)
    post = get_post(ctx.conn, post_id)
    ctx.broker.publish("post_updated", post_json(post, ctx.cfg))
    if post.telegram_message_id is not None:
        try:
            await ctx.tg.edit(post.telegram_message_id, format_post_message(post),
                              post_keyboard(post.id, ctx.settings.base_url))
        except TelegramError:
            log.exception("telegram edit failed for post %s", post_id)
    return True


async def process_pending(ctx: Context) -> None:
    await _sync_pause_alert(ctx, _paused(ctx))
    pending = posts_needing_notify(ctx.conn, ctx.now(), ctx.cfg.notify_retry_hours)
    for post in pending:
        await deliver(ctx, post.id)
    tried = {p.id for p in pending}  # deliver가 이번 주기에 이미 요약을 시도했다
    for post in posts_needing_summary(ctx.conn, ctx.cfg.summary_max_attempts):
        if _paused(ctx) is not None:
            break
        if post.id not in tried:
            await summarize_post(ctx, post.id)
