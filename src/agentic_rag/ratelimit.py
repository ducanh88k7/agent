"""Giới hạn số request vào API theo từng người gọi (token bucket). Bật bằng API_RATE_LIMIT_PER_MIN (0 = tắt).

Khoá người gọi: X-Api-Key > X-User-Id > IP. Sau reverse proxy (Caddy/Nginx) đặt TRUST_PROXY=1 để lấy IP thật từ X-Forwarded-For.
"""
from __future__ import annotations

import os
import threading
import time


class RateLimiter:
    def __init__(self, per_minute: int, burst: int | None = None, *, clock=time.monotonic, max_keys: int = 10000):
        self.rate = per_minute / 60.0                      # token nạp lại mỗi giây
        self.capacity = float(burst or per_minute)
        self._clock, self.max_keys = clock, max_keys
        self._b: dict[str, tuple[float, float]] = {}       # key -> (token còn lại, lần cập nhật cuối)
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> "RateLimiter | None":
        n = int(os.getenv("API_RATE_LIMIT_PER_MIN", "0") or 0)
        burst = os.getenv("API_RATE_LIMIT_BURST")
        return cls(n, int(burst) if burst else None) if n > 0 else None

    def check(self, key: str) -> tuple[bool, float]:
        """(được phép?, số giây nên chờ nếu bị từ chối)."""
        now = self._clock()
        with self._lock:
            tokens, last = self._b.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens >= 1.0:
                self._b[key] = (tokens - 1.0, now)
                ok, wait = True, 0.0
            else:
                self._b[key] = (tokens, now)
                ok, wait = False, (1.0 - tokens) / self.rate
            if len(self._b) > self.max_keys:               # dọn các khoá đã nạp đầy (người gọi không còn hoạt động)
                self._b = {k: v for k, v in self._b.items() if v[0] < self.capacity}
            return ok, wait


def client_key(request) -> str:
    h = request.headers
    if h.get("x-api-key"):
        return "key:" + h["x-api-key"]
    if h.get("x-user-id"):
        return "user:" + h["x-user-id"]
    if os.getenv("TRUST_PROXY") == "1" and h.get("x-forwarded-for"):
        return "ip:" + h["x-forwarded-for"].split(",")[0].strip()
    return "ip:" + (request.client.host if request.client else "unknown")
