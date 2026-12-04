from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.models import RawItem

KST = timezone(timedelta(hours=9))


@dataclass
class NotifyDecision:
    notify: list[RawItem] = field(default_factory=list)
    silent: list[RawItem] = field(default_factory=list)
    burst_count: int = 0  # 0이면 burst 아님


def _is_older_than(item: RawItem, now: datetime, days: int) -> bool:
    if item.precision == "date":
        # 날짜만 공개된 글은 KST 달력 날짜로 비교
        published = item.published_at.astimezone(KST).date()
        return published < now.astimezone(KST).date() - timedelta(days=days)
    return item.published_at < now - timedelta(days=days)


def decide_notifications(
    new_items: list[RawItem],
    *,
    first_run: bool,
    now: datetime,
    freshness_days: int,
    burst_threshold: int,
) -> NotifyDecision:
    if first_run:
        return NotifyDecision(notify=[], silent=list(new_items))
    silent = [i for i in new_items if _is_older_than(i, now, freshness_days)]
    candidates = [i for i in new_items if not _is_older_than(i, now, freshness_days)]
    if len(candidates) > burst_threshold:
        # 입력 순서 유지
        return NotifyDecision(notify=[], silent=list(new_items), burst_count=len(candidates))
    return NotifyDecision(notify=candidates, silent=silent)


def should_backfill_summary(item: RawItem, now: datetime, backfill_days: int) -> bool:
    return not _is_older_than(item, now, backfill_days)
