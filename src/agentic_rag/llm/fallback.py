"""Tự chuyển sang model dự phòng khi model chính gặp lỗi tạm thời (503 quá tải, 429, timeout...) SAU KHI đã hết lượt retry.

Bật bằng:  LLM_FALLBACK_MODEL=gemini-2.5-flash-lite
Chỉ chuyển với lỗi "tạm thời" (cùng tiêu chí với retry_call); lỗi cứng (sai khoá API, prompt hỏng...) vẫn báo ra ngoài.
"""
from __future__ import annotations

import logging
import threading

from ..retry import is_retryable

log = logging.getLogger(__name__)
_tls = threading.local()


def last_fallback_model() -> str | None:
    """Model dự phòng đã được dùng cho lời gọi chat() gần nhất trên luồng này (None nếu không phải dùng)."""
    return getattr(_tls, "used", None)


class FallbackLLM:
    def __init__(self, inner, fallback_model: str):
        self._inner, self.fallback_model = inner, fallback_model

    def __getattr__(self, name):  # name, default_model... đi thẳng xuống client thật
        return getattr(self._inner, name)

    def _primary(self, kw: dict) -> str:
        return kw.get("model") or getattr(self._inner, "default_model", "")

    def _should_fallback(self, kw: dict, exc: Exception) -> bool:
        return bool(self.fallback_model) and self._primary(kw) != self.fallback_model and is_retryable(exc)

    def chat(self, messages, **kw):
        _tls.used = None
        try:
            return self._inner.chat(messages, **kw)
        except Exception as e:  # noqa: BLE001
            if not self._should_fallback(kw, e):
                raise
            log.warning("[fallback] %s lỗi tạm thời (%s) -> chuyển sang %s", self._primary(kw), type(e).__name__, self.fallback_model)
            resp = self._inner.chat(messages, **{**kw, "model": self.fallback_model})
            _tls.used = self.fallback_model
            return resp

    def chat_stream(self, messages, **kw):
        def gen():
            started = False
            try:
                for chunk in self._inner.chat_stream(messages, **kw):
                    started = True
                    yield chunk
                return
            except Exception as e:  # noqa: BLE001
                if started or not self._should_fallback(kw, e):  # đã phát chữ ra rồi thì không thể đổi model giữa chừng
                    raise
                log.warning("[fallback] stream %s lỗi tạm thời (%s) -> chuyển sang %s", self._primary(kw), type(e).__name__, self.fallback_model)
            yield from self._inner.chat_stream(messages, **{**kw, "model": self.fallback_model})
        return gen()
