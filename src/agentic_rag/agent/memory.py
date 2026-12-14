"""Bộ nhớ hội thoại ngắn hạn (cửa sổ N lượt gần nhất). Chỉ giữ văn bản hỏi/đáp, KHÔNG giữ vết tool để tiết kiệm token.
Hỗ trợ cả lưu trữ trong bộ nhớ RAM (MemorySessionStore) và lưu trữ bền vững trong PostgreSQL (PgSessionStore)."""
from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from typing import Callable

from ..llm.base import Message

_SUMMARY_KEY = "__summary__"  # lưu summary ngay trong cột turns (jsonb) để không phải đổi schema bảng chat_sessions


def _chars_per_token() -> float:
    try:
        return max(1.0, float(os.getenv("CHARS_PER_TOKEN", "2.8")))
    except ValueError:
        return 2.8


def encode_turns(session: "Session") -> str:
    items = ([[_SUMMARY_KEY, session.summary]] if session.summary else []) + [list(t) for t in session.turns]
    return json.dumps(items, ensure_ascii=False)


def decode_turns(raw) -> tuple[list[tuple[str, str]], str]:
    items = [tuple(t) for t in raw] if isinstance(raw, list) else []
    if items and items[0][0] == _SUMMARY_KEY:
        return items[1:], items[0][1]
    return items, ""


@dataclass
class Session:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    user_id: str | None = None
    turns: list[tuple[str, str]] = field(default_factory=list)
    max_turns: int = 6
    on_update: Callable[[Session], None] | None = field(default=None, repr=False)
    summary: str = ""  # tóm tắt các lượt cũ đã bị nén (xem agent/summarizer.py)

    def history(self) -> list[Message]:
        out: list[Message] = []
        if self.summary:  # lượt cũ được nén thành một cặp tin nhắn đầu tiên để lịch sử vẫn xen kẽ user/assistant
            out += [Message("user", f"(Tóm tắt các lượt trước trong cuộc hội thoại này) {self.summary}"),
                    Message("assistant", "Mình đã nắm các thông tin ở các lượt trước.")]
        for q, a in self.turns[-self.max_turns:]:
            out += [Message("user", q), Message("assistant", a)]
        return out

    def estimated_tokens(self) -> int:
        """Ước lượng số token của history() theo số ký tự (đủ để quyết định có cần nén hay chưa)."""
        chars = sum(len(m.content or "") for m in self.history())
        return int(chars / _chars_per_token())

    def apply_summary(self, summary: str, keep_recent: int = 2) -> None:
        """Thay các lượt cũ bằng bản tóm tắt, chỉ giữ nguyên `keep_recent` lượt gần nhất."""
        self.summary = summary.strip()
        self.turns = self.turns[-keep_recent:] if keep_recent > 0 else []
        if self.on_update:
            self.on_update(self)

    def add_turn(self, question: str, answer: str) -> None:
        self.turns.append((question, answer))
        self.turns = self.turns[-self.max_turns * 2:]
        if self.on_update:
            self.on_update(self)


class SessionStore:
    """Trong bộ nhớ tiến trình (đủ cho học tập và test nhanh)."""

    def __init__(self, max_turns: int = 6):
        self._s: dict[str, Session] = {}
        self._lock = threading.Lock()
        self.max_turns = max_turns

    def get(self, session_id: str | None, user_id: str | None = None) -> Session:
        with self._lock:
            if session_id and session_id in self._s:
                return self._s[session_id]
            s = Session(id=session_id or uuid.uuid4().hex[:10], user_id=user_id, max_turns=self.max_turns)
            self._s[s.id] = s
            return s


class PgSessionStore:
    """Lưu trữ session trong PostgreSQL. Hỗ trợ multi-worker API và không mất phiên khi restart server."""

    def __init__(self, dsn: str, max_turns: int = 6, auto_init: bool = True):
        self.dsn = dsn
        self.max_turns = max_turns
        if auto_init:
            self._ensure_table()

    def _ensure_table(self) -> None:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    session_id  text PRIMARY KEY,
                    user_id     text,
                    turns       jsonb NOT NULL DEFAULT '[]'::jsonb,
                    created_at  timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at  timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)

    def save(self, session: Session) -> None:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            conn.execute("""
                INSERT INTO chat_sessions (session_id, user_id, turns, updated_at)
                VALUES (%s, %s, %s::jsonb, CURRENT_TIMESTAMP)
                ON CONFLICT (session_id) DO UPDATE SET
                    turns = EXCLUDED.turns,
                    updated_at = CURRENT_TIMESTAMP;
            """, (session.id, session.user_id, encode_turns(session)))

    def get(self, session_id: str | None, user_id: str | None = None) -> Session:
        import psycopg

        if session_id:
            with psycopg.connect(self.dsn) as conn:
                row = conn.execute(
                    "SELECT user_id, turns FROM chat_sessions WHERE session_id = %s",
                    (session_id,)
                ).fetchone()
                if row:
                    stored_user_id, raw_turns = row
                    turns, summary = decode_turns(raw_turns)
                    return Session(
                        id=session_id,
                        user_id=stored_user_id,
                        turns=turns,
                        summary=summary,
                        max_turns=self.max_turns,
                        on_update=self.save,
                    )

        # Tạo mới session nếu chưa có
        sid = session_id or uuid.uuid4().hex[:10]
        s = Session(id=sid, user_id=user_id, max_turns=self.max_turns, on_update=self.save)
        self.save(s)
        return s


def make_session_store(settings) -> SessionStore | PgSessionStore:
    backend = getattr(settings, "session_store", "memory")
    if backend == "postgres":
        return PgSessionStore(settings.database_url, max_turns=settings.history_turns)
    if backend == "memory":
        return SessionStore(max_turns=settings.history_turns)
    raise ValueError(f"SESSION_STORE không hợp lệ: {backend!r} (memory | postgres)")
