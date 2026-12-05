"""Лимит запросов в окно времени на ключ или IP (скользящее окно, в памяти процесса).

Ограничение MVP: состояние живёт в одном процессе, поэтому шлюз запускается с одним
воркером uvicorn. Когда понадобится несколько процессов — вынести счётчики в Redis.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Callable, Hashable

# Когда накопилось больше стольких ключей, выбрасываем тех, чьё окно уже истекло (иначе IP копятся вечно).
PURGE_THRESHOLD = 10_000


class RateLimiter:
    def __init__(self, window: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.window = window
        self.clock = clock
        self._hits: dict[Hashable, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: Hashable, limit: int) -> float:
        """Вернуть 0.0, если запрос разрешён (и засчитать его), иначе — через сколько секунд повторить."""
        now = self.clock()
        with self._lock:
            if len(self._hits) > PURGE_THRESHOLD:
                self._purge(now)
            hits = self._hits[key]
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= limit:
                return max(self.window - (now - hits[0]), 0.1)
            hits.append(now)
            return 0.0

    def _purge(self, now: float) -> None:
        for k in [k for k, h in self._hits.items() if not h or now - h[-1] >= self.window]:
            del self._hits[k]
