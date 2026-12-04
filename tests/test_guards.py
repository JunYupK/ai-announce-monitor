from datetime import datetime, timedelta, timezone

from app.guards import decide_notifications, should_backfill_summary
from app.models import RawItem
from tests.conftest import NOW


def item(hours_ago=0, days_ago=0, date_only_days_ago=None, title="t"):
    if date_only_days_ago is not None:
        day = NOW.astimezone(timezone.utc).date() - timedelta(days=date_only_days_ago)
        published = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
        precision = "date"
    else:
        published = NOW - timedelta(hours=hours_ago, days=days_ago)
        precision = "time"
    return RawItem("openai", "OpenAI", title, "https://openai.com/x", published, precision, "")


def decide(items, **kw):
    args = dict(first_run=False, now=NOW, freshness_days=3, burst_threshold=8)
    args.update(kw)
    return decide_notifications(items, **args)


def test_first_run_is_silent():
    d = decide([item(hours_ago=1)], first_run=True)
    assert d.notify == [] and len(d.silent) == 1 and d.burst_count == 0


def test_old_items_are_silent():
    d = decide([item(days_ago=4), item(hours_ago=2)])
    assert len(d.notify) == 1 and len(d.silent) == 1


def test_date_precision_item_from_three_days_ago_still_notifies():
    assert len(decide([item(date_only_days_ago=3)]).notify) == 1


def test_date_precision_item_from_four_days_ago_is_silent():
    d = decide([item(date_only_days_ago=4)])
    assert d.notify == [] and len(d.silent) == 1


def test_burst_over_8_becomes_single_alert():
    d = decide([item(hours_ago=1) for _ in range(9)])
    assert d.notify == [] and d.burst_count == 9 and len(d.silent) == 9


def test_exactly_8_is_not_burst():
    d = decide([item(hours_ago=1) for _ in range(8)])
    assert len(d.notify) == 8 and d.burst_count == 0


def test_stale_items_do_not_count_toward_burst():
    items = [item(hours_ago=1) for _ in range(8)] + [item(days_ago=5) for _ in range(5)]
    d = decide(items)
    assert len(d.notify) == 8 and len(d.silent) == 5 and d.burst_count == 0


def test_order_is_preserved():
    items = [item(hours_ago=1, title="a"), item(days_ago=9, title="b"),
             item(hours_ago=2, title="c"), item(days_ago=8, title="d")]
    d = decide(items)
    assert [i.title for i in d.notify] == ["a", "c"]
    assert [i.title for i in d.silent] == ["b", "d"]


def test_backfill_only_last_10_days():
    assert should_backfill_summary(item(days_ago=9), NOW, 10) is True
    assert should_backfill_summary(item(days_ago=11), NOW, 10) is False


def test_backfill_date_precision_uses_calendar_days():
    assert should_backfill_summary(item(date_only_days_ago=10), NOW, 10) is True
    assert should_backfill_summary(item(date_only_days_ago=11), NOW, 10) is False
