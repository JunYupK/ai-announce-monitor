from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Precision = Literal["time", "date"]


@dataclass(frozen=True)
class RawItem:
    source: str
    company: str
    title: str
    url: str | None
    published_at: datetime  # UTC aware
    precision: Precision
    excerpt: str = ""


@dataclass
class Post:
    id: int
    source: str
    company: str
    url: str | None
    url_key: str
    title: str
    title_ko: str | None
    summary: list[str] | None
    published_at: datetime
    precision: Precision
    detected_at: datetime
    summary_status: Literal["pending", "done", "failed", "skipped"]
    summary_attempts: int
    notify_state: Literal["pending", "sent", "skipped"]
    notified_at: datetime | None
    telegram_message_id: int | None
    excerpt: str


@dataclass
class SourceStatus:
    source: str
    last_run_at: datetime | None
    last_success_at: datetime | None
    consecutive_failures: int
    last_error: str | None
    last_item_count: int
    alerted: bool
