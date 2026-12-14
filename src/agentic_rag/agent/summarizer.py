"""Kiểm soát độ dài hội thoại: khi lịch sử vượt ngân sách token thì nén các lượt cũ thành một bản tóm tắt.

Tắt/bật bằng HISTORY_TOKEN_BUDGET (mặc định 1500 token ước lượng; 0 = tắt, giữ hành vi cũ chỉ cắt theo số lượt).
Chỉ nén khi vượt ngân sách (hiếm), dùng model nhanh, và giữ nguyên 2 lượt gần nhất để mạch hội thoại không bị đứt.
"""
from __future__ import annotations

import logging
import os

from ..llm.base import Message

log = logging.getLogger(__name__)

SUMMARY_SYSTEM = (
    "You compress a conversation between a student and a university assistant into a short memory note, in Vietnamese. "
    "Keep: the student's major/faculty/year if stated, numbers (credits, dates, amounts), decisions, and open questions. "
    "Drop greetings and filler. Merge with the previous summary if given. Max 120 words. Output only the note."
)


def _extractive_fallback(prev: str, turns: list[tuple[str, str]], max_chars: int = 600) -> str:
    """Không gọi được LLM thì ghép tạm các câu hỏi cũ (cắt ngắn) thay vì mất hẳn ngữ cảnh."""
    parts = ([prev] if prev else []) + [f"Hỏi: {q[:100]}" for q, _ in turns]
    return " | ".join(parts)[-max_chars:]


def maybe_summarize(llm, settings, session, *, budget_tokens: int | None = None, keep_recent: int = 2) -> bool:
    budget = int(os.getenv("HISTORY_TOKEN_BUDGET", "1500")) if budget_tokens is None else budget_tokens
    if budget <= 0 or len(session.turns) <= keep_recent or session.estimated_tokens() <= budget:
        return False
    old = session.turns[:-keep_recent]
    transcript = "\n".join(f"Student: {q}\nAssistant: {a}" for q, a in old)
    prompt = f"Previous summary: {session.summary or '(none)'}\n\nConversation to compress:\n{transcript}"
    try:
        resp = llm.chat([Message("user", prompt)], system=SUMMARY_SYSTEM, model=settings.fast_model, max_tokens=400,
                        trace_label="history-summary")
        summary = (resp.text or "").strip() or _extractive_fallback(session.summary, old)
    except Exception as e:  # noqa: BLE001 - tóm tắt lỗi không được làm hỏng câu trả lời đã có
        log.warning("[summary] lỗi %s, dùng bản rút gọn thay thế", type(e).__name__)
        summary = _extractive_fallback(session.summary, old)
    session.apply_summary(summary, keep_recent)
    return True
