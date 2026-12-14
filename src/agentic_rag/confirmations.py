"""Human-in-the-loop qua HTTP: tool ghi KHÔNG chạy ngay mà tạo "yêu cầu chờ xác nhận"; người dùng bấm xác nhận ở POST /confirm.

Luồng: agent đề nghị gọi tool ghi -> callback confirm tạo yêu cầu (mã ngẫu nhiên, gắn với user_id, hết hạn sau TTL) và trả lời agent
rằng hành động CHƯA được thực hiện -> /chat trả kèm `pending_actions` để giao diện hiện nút Xác nhận/Từ chối -> /confirm mới thực thi.
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass


@dataclass
class PendingAction:
    id: str
    user_id: str
    session_id: str
    tool: str
    args: dict
    expires_at: float

    def public(self) -> dict:
        return {"action_id": self.id, "tool": self.tool, "args": self.args, "expires_in_s": max(0, int(self.expires_at - time.time()))}


class PendingActions:
    def __init__(self, ttl_s: float = 600, clock=time.time):
        self.ttl_s, self._clock = ttl_s, clock
        self._items: dict[str, PendingAction] = {}
        self._lock = threading.Lock()

    def _purge(self) -> None:
        now = self._clock()
        for k in [k for k, v in self._items.items() if v.expires_at <= now]:
            del self._items[k]

    def create(self, user_id: str, session_id: str, tool: str, args: dict) -> PendingAction:
        with self._lock:
            self._purge()
            a = PendingAction(secrets.token_hex(8), user_id, session_id, tool, dict(args), self._clock() + self.ttl_s)
            self._items[a.id] = a
            return a

    def list_for(self, user_id: str, session_id: str | None = None) -> list[PendingAction]:
        with self._lock:
            self._purge()
            return [a for a in self._items.values() if a.user_id == user_id and (session_id is None or a.session_id == session_id)]

    def take(self, action_id: str, user_id: str) -> PendingAction | None:
        """Lấy và xoá yêu cầu (dùng được đúng một lần). Sai chủ sở hữu hoặc hết hạn => None."""
        with self._lock:
            self._purge()
            a = self._items.get(action_id)
            if a is None or a.user_id != user_id:
                return None
            del self._items[action_id]
            return a


def make_confirm_callback(pending: PendingActions, user_id: str | None, session_id: str):
    """Callback cho ToolContext.confirm: không bao giờ tự cho phép; tạo yêu cầu chờ và trả thông điệp cho agent."""
    def confirm(tool: str, args: dict):
        if not user_id:
            return "Hành động này cần người dùng đăng nhập và xác nhận nên KHÔNG được thực hiện."
        a = pending.create(user_id, session_id, tool, args)
        return (f"Đã tạo yêu cầu #{a.id} chờ người dùng xác nhận trên giao diện. Hành động CHƯA được thực hiện; "
                f"hãy báo người dùng bấm Xác nhận (hoặc Từ chối) để hoàn tất.")
    return confirm
