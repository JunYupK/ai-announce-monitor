import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from app.models import Post, RawItem, SourceStatus

KST = timezone(timedelta(hours=9))
COMPANIES = ["OpenAI", "Google", "xAI", "Anthropic"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    url TEXT,
    url_key TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    title_ko TEXT,
    summary_json TEXT,
    published_at TEXT NOT NULL,
    published_precision TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    summary_status TEXT NOT NULL DEFAULT 'pending',
    summary_attempts INTEGER NOT NULL DEFAULT 0,
    notify_state TEXT NOT NULL DEFAULT 'pending',
    notified_at TEXT,
    telegram_message_id INTEGER,
    rss_excerpt TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_posts_pub ON posts(published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_posts_source ON posts(source);
CREATE TABLE IF NOT EXISTS source_status (
    source TEXT PRIMARY KEY,
    last_run_at TEXT,
    last_success_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    last_item_count INTEGER NOT NULL DEFAULT 0,
    alerted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS api_usage (
    month TEXT PRIMARY KEY,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    est_cost_usd REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def _ts(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def connect(path: str) -> sqlite3.Connection:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    # asyncio 태스크와 FastAPI 스레드풀 라우트가 연결 하나를 같이 쓴다
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _post(r: sqlite3.Row) -> Post:
    return Post(
        id=r["id"], source=r["source"], company=r["company"], url=r["url"],
        url_key=r["url_key"], title=r["title"], title_ko=r["title_ko"],
        summary=json.loads(r["summary_json"]) if r["summary_json"] else None,
        published_at=_dt(r["published_at"]), precision=r["published_precision"],
        detected_at=_dt(r["detected_at"]), summary_status=r["summary_status"],
        summary_attempts=r["summary_attempts"], notify_state=r["notify_state"],
        notified_at=_dt(r["notified_at"]), telegram_message_id=r["telegram_message_id"],
        excerpt=r["rss_excerpt"],
    )


def insert_post(conn, item: RawItem, url_key: str, detected_at: datetime,
                summary_status: str, notify_state: str) -> int | None:
    cur = conn.execute(
        "INSERT OR IGNORE INTO posts (source, company, url, url_key, title, published_at,"
        " published_precision, detected_at, summary_status, notify_state, rss_excerpt)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (item.source, item.company, item.url, url_key, item.title, _ts(item.published_at),
         item.precision, _ts(detected_at), summary_status, notify_state, item.excerpt),
    )
    conn.commit()
    return cur.lastrowid if cur.rowcount else None


def url_key_exists(conn, url_key: str) -> bool:
    return conn.execute("SELECT 1 FROM posts WHERE url_key=?", (url_key,)).fetchone() is not None


def has_any_post(conn, source: str) -> bool:
    return conn.execute("SELECT 1 FROM posts WHERE source=? LIMIT 1", (source,)).fetchone() is not None


def get_post(conn, post_id: int) -> Post | None:
    r = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    return _post(r) if r else None


def list_posts(conn, limit: int = 50, before_id: int | None = None,
               company: str | None = None, q: str | None = None) -> list[Post]:
    where, args = [], []
    if before_id is not None:
        where.append("(published_at, id) < (SELECT published_at, id FROM posts WHERE id=?)")
        args.append(before_id)
    if company:
        where.append("company=?")
        args.append(company)
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(title LIKE ? ESCAPE '\\' OR title_ko LIKE ? ESCAPE '\\'"
                     " OR summary_json LIKE ? ESCAPE '\\')")
        args += [like, like, like]
    sql = "SELECT * FROM posts"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY published_at DESC, id DESC LIMIT ?"
    args.append(limit)
    return [_post(r) for r in conn.execute(sql, args)]


def set_summary(conn, post_id: int, title_ko: str, summary: list[str]) -> None:
    conn.execute(
        "UPDATE posts SET title_ko=?, summary_json=?, summary_status='done' WHERE id=?",
        (title_ko, json.dumps(summary, ensure_ascii=False), post_id),
    )
    conn.commit()


def skip_summary(conn, post_id: int) -> None:
    conn.execute("UPDATE posts SET summary_status='skipped' WHERE id=? AND summary_status='pending'",
                 (post_id,))
    conn.commit()


def bump_summary_attempt(conn, post_id: int, max_attempts: int) -> None:
    conn.execute(
        "UPDATE posts SET summary_attempts=summary_attempts+1,"
        " summary_status=CASE WHEN summary_attempts+1>=? THEN 'failed' ELSE summary_status END"
        " WHERE id=? AND summary_status='pending'",
        (max_attempts, post_id),
    )
    conn.commit()


def posts_needing_summary(conn, max_attempts: int) -> list[Post]:
    rows = conn.execute(
        "SELECT * FROM posts WHERE summary_status='pending' AND summary_attempts<?"
        " ORDER BY id", (max_attempts,))
    return [_post(r) for r in rows]


def posts_needing_notify(conn, now: datetime, retry_hours: int) -> list[Post]:
    cutoff = _ts(now - timedelta(hours=retry_hours))
    rows = conn.execute(
        "SELECT * FROM posts WHERE notify_state='pending' AND detected_at>=? ORDER BY id",
        (cutoff,))
    return [_post(r) for r in rows]


def mark_notified(conn, post_id: int, message_id: int, at: datetime) -> None:
    conn.execute(
        "UPDATE posts SET notify_state='sent', telegram_message_id=?, notified_at=? WHERE id=?",
        (message_id, _ts(at), post_id))
    conn.commit()


def add_usage(conn, month: str, input_tokens: int, output_tokens: int, cost_usd: float) -> None:
    conn.execute(
        "INSERT INTO api_usage (month, input_tokens, output_tokens, est_cost_usd) VALUES (?,?,?,?)"
        " ON CONFLICT(month) DO UPDATE SET input_tokens=input_tokens+excluded.input_tokens,"
        " output_tokens=output_tokens+excluded.output_tokens,"
        " est_cost_usd=est_cost_usd+excluded.est_cost_usd",
        (month, input_tokens, output_tokens, cost_usd))
    conn.commit()


def month_cost(conn, month: str) -> float:
    r = conn.execute("SELECT est_cost_usd FROM api_usage WHERE month=?", (month,)).fetchone()
    return r[0] if r else 0.0


def get_meta(conn, key: str) -> str | None:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else None


def set_meta(conn, key: str, value: str | None) -> None:
    if value is None:
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
    else:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    conn.commit()


def _status(r: sqlite3.Row) -> SourceStatus:
    return SourceStatus(
        source=r["source"], last_run_at=_dt(r["last_run_at"]),
        last_success_at=_dt(r["last_success_at"]),
        consecutive_failures=r["consecutive_failures"], last_error=r["last_error"],
        last_item_count=r["last_item_count"], alerted=bool(r["alerted"]))


def get_source_status(conn, source: str) -> SourceStatus | None:
    r = conn.execute("SELECT * FROM source_status WHERE source=?", (source,)).fetchone()
    return _status(r) if r else None


def save_source_status(conn, st: SourceStatus) -> None:
    conn.execute(
        "INSERT INTO source_status (source, last_run_at, last_success_at, consecutive_failures,"
        " last_error, last_item_count, alerted) VALUES (?,?,?,?,?,?,?)"
        " ON CONFLICT(source) DO UPDATE SET last_run_at=excluded.last_run_at,"
        " last_success_at=excluded.last_success_at,"
        " consecutive_failures=excluded.consecutive_failures, last_error=excluded.last_error,"
        " last_item_count=excluded.last_item_count, alerted=excluded.alerted",
        (st.source, _ts(st.last_run_at), _ts(st.last_success_at), st.consecutive_failures,
         st.last_error, st.last_item_count, int(st.alerted)))
    conn.commit()


def all_source_status(conn) -> list[SourceStatus]:
    return [_status(r) for r in conn.execute("SELECT * FROM source_status ORDER BY source")]


def stats(conn, now: datetime) -> dict:
    kst_now = now.astimezone(KST)
    day_start = kst_now.replace(hour=0, minute=0, second=0, microsecond=0)
    today = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE published_at>=? AND published_at<?",
        (_ts(day_start), _ts(day_start + timedelta(days=1)))).fetchone()[0]
    week_start = _ts(now - timedelta(days=7))
    per = {c: 0 for c in COMPANIES}
    for r in conn.execute(
            "SELECT company, COUNT(*) n FROM posts WHERE published_at>=? AND published_at<=?"
            " GROUP BY company", (week_start, _ts(now))):
        per[r["company"]] = r["n"]
    week = sum(per.values())
    top = max(per, key=per.get) if week else None
    last = conn.execute("SELECT MAX(last_run_at) FROM source_status").fetchone()[0]
    return {"today": today, "week": week, "top_company": top,
            "per_company_week": per, "last_checked": _dt(last)}
