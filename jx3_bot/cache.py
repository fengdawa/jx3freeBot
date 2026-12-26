"""In-memory, bounded cache for a single event loop."""

from collections import OrderedDict
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from typing import Generic, TypeVar

# The live Chinese servers use UTC+8 year-round, including on hosts without tzdata.
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
Clock = Callable[[], datetime]
K = TypeVar("K")
V = TypeVar("V")


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI)


def game_day(now: datetime) -> date:
    return (now.astimezone(SHANGHAI) - timedelta(hours=7)).date()


def next_reset(now: datetime) -> datetime:
    return datetime.combine(game_day(now) + timedelta(days=1), time(7), SHANGHAI)


class TTLCache(Generic[K, V]):
    def __init__(self, clock: Clock, capacity: int = 512):
        self._clock = clock
        self._capacity = capacity
        self._entries: OrderedDict[K, tuple[datetime, V]] = OrderedDict()

    def get(self, key: K) -> V | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires, value = entry
        if self._clock() >= expires:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return value

    def put(self, key: K, value: V, expires: datetime) -> None:
        self._entries[key] = (expires, value)
        self._entries.move_to_end(key)
        if len(self._entries) > self._capacity:
            self._entries.popitem(last=False)

    def discard(self, key: K) -> None:
        self._entries.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        now = self._clock()
        for key, (expires, _) in list(self._entries.items()):
            if now >= expires:
                del self._entries[key]
        return len(self._entries)
