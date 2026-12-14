"""Cache câu trả lời: exact (khớp câu hỏi đã chuẩn hóa) hoặc semantic (khớp theo độ giống của embedding).

Bật bằng biến môi trường (mặc định TẮT vì cache sai còn tệ hơn không cache):
    CACHE_MODE=off|exact|semantic      CACHE_TTL_S=21600      CACHE_MAX_ITEMS=500      CACHE_SEMANTIC_THRESHOLD=0.95

An toàn dữ liệu (chỉ cache khi chắc chắn dùng chung được):
- chỉ cache lượt ĐẦU của hội thoại (câu theo ngữ cảnh kiểu "còn ngành kia thì sao?" không bao giờ cache);
- không cache câu hỏi cá nhân hoá hoặc phụ thuộc thời gian ("của tôi", "hôm nay", "còn bao nhiêu ngày"...);
- không cache câu trả lời có dùng tool theo người dùng/ngày (get_student_record, date_math, submit_leave_request);
- không cache câu trả lời có cảnh báo hoặc lỗi;
- khoá cache gồm "dấu vân tay" của kho tài liệu + model: nạp lại tài liệu hoặc đổi model thì cache cũ tự vô hiệu.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field

import numpy as np

_TIME_RE = re.compile(r"(hôm nay|ngày mai|hôm qua|tuần (này|sau|trước|tới)|tháng (này|sau|trước|tới)|hiện (tại|nay)|bây giờ|năm nay|"
                      r"còn bao nhiêu ngày|đến hạn chưa|hạn chót|sắp tới)", re.I)
_PERSONAL_RE = re.compile(r"(của (tôi|mình|em|con)\b|\b(điểm|học phí|học bổng|hồ sơ|đơn)\s+(của\s+)?(tôi|mình|em)\b|"
                          r"\b(tôi|em|mình)\s+(đang|đã|có thể|muốn|bị|được)\b)", re.I)
_USER_BOUND_TOOLS = {"get_student_record", "date_math", "submit_leave_request"}
_CACHEABLE_ROUTES = {"rag", "plan", "agent"}


def normalize(question: str) -> str:
    q = unicodedata.normalize("NFC", question).lower().strip()
    q = re.sub(r"[^\w\s]", " ", q)
    return re.sub(r"\s+", " ", q).strip()


def is_cacheable_question(question: str) -> bool:
    return not (_TIME_RE.search(question) or _PERSONAL_RE.search(question))


@dataclass
class CacheHit:
    text: str
    route: str
    sources: list
    kind: str          # exact | semantic
    score: float = 1.0


@dataclass
class _Entry:
    text: str
    route: str
    sources: list
    ts: float
    vec: np.ndarray | None = field(default=None, repr=False)


class AnswerCache:
    def __init__(self, mode: str, pipeline, model: str, *, ttl_s: float = 21600, max_items: int = 500, threshold: float = 0.95,
                 clock=time.monotonic):
        self.mode, self.pipeline, self.model = mode, pipeline, model
        self.ttl_s, self.max_items, self.threshold, self._clock = ttl_s, max_items, threshold, clock
        self._lock = threading.Lock()
        self._items: "OrderedDict[str, _Entry]" = OrderedDict()
        self._pending_vec: dict[str, np.ndarray] = {}
        self._fp: str | None = None
        self.stats = {"hit_exact": 0, "hit_semantic": 0, "miss": 0, "stored": 0}

    # ------------------------------------------------------------------ khoá
    def fingerprint(self) -> str:
        if self._fp is None:  # băm toàn bộ nội dung chunk một lần mỗi tiến trình (khởi động lại sau khi ingest là đủ)
            h = hashlib.sha1()
            for t in sorted(self.pipeline.store.all_chunk_texts()):
                h.update(t.encode("utf-8"))
            self._fp = h.hexdigest()[:12]
        return self._fp

    def _key(self, question: str) -> str:
        return hashlib.sha1(f"{normalize(question)}|{self.fingerprint()}|{self.model}".encode("utf-8")).hexdigest()

    def _fresh(self, e: _Entry) -> bool:
        return self._clock() - e.ts <= self.ttl_s

    # ------------------------------------------------------------------ tra cứu / lưu
    def lookup(self, question: str, history) -> CacheHit | None:
        if self.mode == "off" or history or not is_cacheable_question(question):
            return None
        key = self._key(question)
        with self._lock:
            e = self._items.get(key)
            if e and self._fresh(e):
                self._items.move_to_end(key)
                self.stats["hit_exact"] += 1
                return CacheHit(e.text, e.route, e.sources, "exact")
            if e:
                del self._items[key]
        if self.mode == "semantic":
            try:
                vec = np.asarray(self.pipeline.embedder.embed_query(question), dtype=float)
            except Exception:  # noqa: BLE001 - embedding lỗi thì coi như không có cache
                vec = None
            if vec is not None:
                self._pending_vec[key] = vec
                with self._lock:
                    best, best_score = None, 0.0
                    for k, cand in self._items.items():
                        if cand.vec is None or not self._fresh(cand):
                            continue
                        sc = float(np.dot(vec, cand.vec) / ((np.linalg.norm(vec) * np.linalg.norm(cand.vec)) or 1.0))
                        if sc > best_score:
                            best, best_score = k, sc
                    if best is not None and best_score >= self.threshold:
                        self._items.move_to_end(best)
                        c = self._items[best]
                        self.stats["hit_semantic"] += 1
                        return CacheHit(c.text, c.route, c.sources, "semantic", best_score)
        with self._lock:
            self.stats["miss"] += 1
        return None

    def should_store(self, question, history, text, route, warnings, events) -> bool:
        if self.mode == "off" or history or route not in _CACHEABLE_ROUTES or warnings or not text.strip():
            return False
        if not is_cacheable_question(question):
            return False
        return not any(e.get("kind") == "tool" and e.get("name") in _USER_BOUND_TOOLS for e in events)

    def store(self, question, history, text, route, sources, warnings, events) -> bool:
        try:
            if not self.should_store(question, history, text, route, warnings, events):
                return False
            key = self._key(question)
            vec = self._pending_vec.pop(key, None)
            if self.mode == "semantic" and vec is None:
                vec = np.asarray(self.pipeline.embedder.embed_query(question), dtype=float)
            with self._lock:
                self._items[key] = _Entry(text, route, list(sources), self._clock(), vec)
                self._items.move_to_end(key)
                while len(self._items) > self.max_items:
                    self._items.popitem(last=False)
                self.stats["stored"] += 1
            return True
        except Exception:  # noqa: BLE001 - cache hỏng không được làm hỏng câu trả lời
            return False

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def make_cache(settings, pipeline) -> AnswerCache | None:
    mode = os.getenv("CACHE_MODE", "off").strip().lower()
    if mode not in ("exact", "semantic"):
        return None
    return AnswerCache(mode, pipeline, settings.main_model,
                       ttl_s=float(os.getenv("CACHE_TTL_S", "21600")), max_items=int(os.getenv("CACHE_MAX_ITEMS", "500")),
                       threshold=float(os.getenv("CACHE_SEMANTIC_THRESHOLD", "0.95")))
