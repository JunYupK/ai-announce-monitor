import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app.db import (
    add_usage, all_source_status, bump_summary_attempt, get_meta, get_post,
    get_source_status, has_any_post, insert_post, list_posts, mark_notified,
    month_cost, posts_needing_notify, posts_needing_summary, save_source_status,
    set_meta, set_summary, stats, url_key_exists,
)
from app.models import SourceStatus
from tests.conftest import NOW


def _ins(conn, item, key, **kw):
    return insert_post(conn, item, key, kw.get("at", NOW), kw.get("ss", "pending"), kw.get("ns", "pending"))


def test_connect_creates_dir_and_wal(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert isinstance(conn.execute("select 1").fetchone(), sqlite3.Row)


def test_insert_post_dedups_on_url_key(conn, raw_item):
    a = insert_post(conn, raw_item, "openai:openai.com/index/x", NOW, "pending", "pending")
    b = insert_post(conn, raw_item, "openai:openai.com/index/x", NOW, "pending", "pending")
    assert isinstance(a, int) and b is None
    assert url_key_exists(conn, "openai:openai.com/index/x")
    assert not url_key_exists(conn, "nope")


def test_get_post_roundtrip_and_has_any_post(conn, raw_item):
    assert not has_any_post(conn, "openai")
    pid = _ins(conn, raw_item, "k1")
    assert has_any_post(conn, "openai") and not has_any_post(conn, "xai")
    p = get_post(conn, pid)
    assert p.excerpt == "ex" and p.title == "Hello" and p.summary is None
    assert p.published_at == NOW and p.published_at.tzinfo is not None
    assert p.summary_status == "pending" and p.notify_state == "pending"
    assert get_post(conn, 999) is None


def test_set_summary_and_attempts(conn, raw_item):
    pid = _ins(conn, raw_item, "k1")
    bump_summary_attempt(conn, pid, 2)
    assert get_post(conn, pid).summary_attempts == 1
    assert get_post(conn, pid).summary_status == "pending"
    assert [p.id for p in posts_needing_summary(conn, 2)] == [pid]
    bump_summary_attempt(conn, pid, 2)
    p = get_post(conn, pid)
    assert p.summary_attempts == 2 and p.summary_status == "failed"
    assert posts_needing_summary(conn, 2) == []
    pid2 = _ins(conn, raw_item, "k2")
    set_summary(conn, pid2, "제목", ["a", "b", "c"])
    p2 = get_post(conn, pid2)
    assert p2.title_ko == "제목" and p2.summary == ["a", "b", "c"] and p2.summary_status == "done"


def test_posts_needing_notify_respects_24h_window(conn, raw_item):
    old = _ins(conn, raw_item, "old", at=NOW - timedelta(hours=25))
    new = _ins(conn, raw_item, "new", at=NOW - timedelta(hours=1))
    skipped = _ins(conn, raw_item, "sk", at=NOW - timedelta(hours=1), ns="skipped")
    ids = [p.id for p in posts_needing_notify(conn, NOW, 24)]
    assert new in ids and old not in ids and skipped not in ids
    mark_notified(conn, new, 77, NOW)
    p = get_post(conn, new)
    assert p.notify_state == "sent" and p.telegram_message_id == 77 and p.notified_at == NOW
    assert posts_needing_notify(conn, NOW, 24) == []


def test_list_posts_order_filter_paging(conn, raw_item):
    a = _ins(conn, replace(raw_item, published_at=NOW - timedelta(hours=2)), "a")
    b = _ins(conn, replace(raw_item, company="Google", source="gemini", published_at=NOW), "b")
    c = _ins(conn, replace(raw_item, published_at=NOW), "c")
    assert [p.id for p in list_posts(conn)] == [c, b, a]
    assert [p.id for p in list_posts(conn, limit=1)] == [c]
    assert [p.id for p in list_posts(conn, before_id=c)] == [b, a]
    assert [p.id for p in list_posts(conn, company="Google")] == [b]
    set_summary(conn, a, "한글제목", ["요약줄 unique"])
    assert [p.id for p in list_posts(conn, q="한글")] == [a]
    assert [p.id for p in list_posts(conn, q="unique")] == [a]
    assert len(list_posts(conn, q="Hello")) == 3


def test_meta_usage_source_status(conn):
    assert get_meta(conn, "k") is None
    set_meta(conn, "k", "v")
    assert get_meta(conn, "k") == "v"
    set_meta(conn, "k", None)
    assert get_meta(conn, "k") is None
    assert month_cost(conn, "2026-12") == 0.0
    add_usage(conn, "2026-12", 100, 50, 0.25)
    add_usage(conn, "2026-12", 10, 5, 0.5)
    assert month_cost(conn, "2026-12") == 0.75
    assert get_source_status(conn, "openai") is None
    st = SourceStatus("openai", NOW, None, 2, "boom", 0, True)
    save_source_status(conn, st)
    assert get_source_status(conn, "openai") == st
    st2 = replace(st, consecutive_failures=0, alerted=False, last_success_at=NOW)
    save_source_status(conn, st2)
    assert all_source_status(conn) == [st2]


def test_stats_counts_today_in_kst(conn, raw_item):
    now = datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc)  # KST 12/4 10:00
    _ins(conn, replace(raw_item, published_at=datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc)), "a")  # KST 12/4 01:30
    _ins(conn, replace(raw_item, published_at=datetime(2026, 12, 3, 14, 30, tzinfo=timezone.utc)), "b")  # KST 12/3 23:30
    _ins(conn, replace(raw_item, company="Anthropic", source="anthropic", published_at=now - timedelta(days=6)), "c")
    _ins(conn, replace(raw_item, published_at=now - timedelta(days=8)), "d")
    save_source_status(conn, SourceStatus("openai", now - timedelta(minutes=5), None, 0, None, 1, False))
    save_source_status(conn, SourceStatus("xai", now - timedelta(minutes=1), None, 0, None, 1, False))
    s = stats(conn, now)
    assert s["today"] == 1
    assert s["week"] == 3
    assert s["top_company"] == "OpenAI"
    assert s["per_company_week"] == {"OpenAI": 2, "Google": 0, "xAI": 0, "Anthropic": 1}
    assert s["last_checked"] == now - timedelta(minutes=1)


def test_stats_empty(conn):
    s = stats(conn, NOW)
    assert s["today"] == 0 and s["week"] == 0 and s["top_company"] is None
    assert s["last_checked"] is None
    assert s["per_company_week"] == {"OpenAI": 0, "Google": 0, "xAI": 0, "Anthropic": 0}


def test_connect_shared_across_threads_with_busy_timeout(conn, raw_item):
    import threading

    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    pid = _ins(conn, raw_item, "k")
    out = []
    t = threading.Thread(target=lambda: out.append(get_post(conn, pid).title))
    t.start()
    t.join()
    assert out == [raw_item.title]


def test_bump_summary_attempt_only_touches_pending(conn, raw_item):
    for status in ("done", "skipped", "failed"):
        pid = _ins(conn, raw_item, f"k-{status}", ss=status)
        bump_summary_attempt(conn, pid, 1)
        p = get_post(conn, pid)
        assert p.summary_status == status and p.summary_attempts == 0
