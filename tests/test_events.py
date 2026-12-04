import pytest

from app.events import EventBroker, TooManyConnections


def test_broker_limits_per_ip_and_total():
    b = EventBroker(max_total=4, max_per_ip=3)
    for _ in range(3):
        b.subscribe("1.1.1.1")
    with pytest.raises(TooManyConnections):
        b.subscribe("1.1.1.1")
    b.subscribe("2.2.2.2")
    with pytest.raises(TooManyConnections):
        b.subscribe("3.3.3.3")


def test_unsubscribe_frees_slots():
    b = EventBroker(max_total=2, max_per_ip=1)
    q = b.subscribe("1.1.1.1")
    with pytest.raises(TooManyConnections):
        b.subscribe("1.1.1.1")
    b.unsubscribe("1.1.1.1", q)
    b.unsubscribe("1.1.1.1", q)  # 두 번 불러도 안전
    b.subscribe("1.1.1.1")
    b.subscribe("2.2.2.2")


def test_publish_reaches_all_queues_and_skips_full():
    b = EventBroker()
    q1 = b.subscribe("1.1.1.1")
    q2 = b.subscribe("2.2.2.2")
    while not q2.full():
        q2.put_nowait(("filler", {}))
    b.publish("post_added", {"id": 1})
    assert q1.get_nowait() == ("post_added", {"id": 1})
    assert q2.qsize() == q2.maxsize  # 가득 찬 큐는 건너뜀(예외 없음)
