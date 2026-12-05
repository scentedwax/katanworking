"""Лимит запросов в минуту на ключ (скользящее окно, в памяти процесса).

Ограничение MVP: состояние живёт в одном процессе, поэтому шлюз запускается с одним
воркером uvicorn. Когда понадобится несколько процессов — вынести счётчики в Redis.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Callable


class RateLimiter:
    def __init__(self, window: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.window = window
        self.clock = clock
        self._hits: dict[int, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key_id: int, limit: int) -> float:
        """Вернуть 0.0, если запрос разрешён (и засчитать его), иначе — через сколько секунд повторить."""
        now = self.clock()
        with self._lock:
            hits = self._hits[key_id]
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= limit:
                return max(self.window - (now - hits[0]), 0.1)
            hits.append(now)
            return 0.0
