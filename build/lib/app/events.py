import asyncio
import logging

log = logging.getLogger(__name__)

QUEUE_SIZE = 100


class TooManyConnections(Exception):
    pass


class EventBroker:
    """SSE 구독자에게 이벤트를 나눠준다. 큐 항목은 (event, data) 튜플."""

    def __init__(self, max_total: int = 50, max_per_ip: int = 3):
        self.max_total = max_total
        self.max_per_ip = max_per_ip
        self._subs: dict[str, list[asyncio.Queue]] = {}

    def _total(self) -> int:
        return sum(len(qs) for qs in self._subs.values())

    def subscribe(self, ip: str) -> asyncio.Queue:
        if self._total() >= self.max_total or len(self._subs.get(ip, [])) >= self.max_per_ip:
            raise TooManyConnections(ip)
        q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subs.setdefault(ip, []).append(q)
        return q

    def unsubscribe(self, ip: str, q: asyncio.Queue) -> None:
        qs = self._subs.get(ip)
        if not qs or q not in qs:
            return
        qs.remove(q)
        if not qs:
            del self._subs[ip]

    def publish(self, event: str, data: dict) -> None:
        for qs in self._subs.values():
            for q in qs:
                try:
                    q.put_nowait((event, data))
                except asyncio.QueueFull:
                    log.warning("SSE queue full, dropping %s", event)
