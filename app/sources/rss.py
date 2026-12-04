import calendar
import html
import re
from datetime import datetime, timezone

import feedparser

from app.config import SourceConfig
from app.models import RawItem

EXCERPT_MAX = 500
_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")


class FeedParseError(ValueError):
    """Response was not a parseable feed (HTML challenge page, malformed XML)."""


def _excerpt(summary: str) -> str:
    text = html.unescape(_TAG_RE.sub(" ", summary))
    return _WS_RE.sub(" ", text).strip()[:EXCERPT_MAX]


def parse_rss(xml: str, source: SourceConfig, now: datetime) -> list[RawItem]:
    feed = feedparser.parse(xml)
    if not feed.entries and (feed.bozo or not feed.version):
        reason = feed.get("bozo_exception") or "no feed root element"
        raise FeedParseError(f"{source.name}: not a valid feed ({type(reason).__name__}: {reason})")
    items: list[RawItem] = []
    for entry in feed.entries:
        title = (entry.get("title") or "").strip()
        if not title:
            continue
        parsed = entry.get("published_parsed") or entry.get("updated_parsed")
        if parsed:
            published = datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
        else:
            published = now  # 날짜 없음/파싱 불가: 감지 시각 사용
        items.append(
            RawItem(
                source=source.name,
                company=source.company,
                title=title,
                url=(entry.get("link") or "").strip() or None,
                published_at=published,
                precision="time",
                excerpt=_excerpt(entry.get("summary") or ""),
            )
        )
    return items
