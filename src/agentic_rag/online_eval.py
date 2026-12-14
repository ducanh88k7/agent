"""Chấm điểm trực tiếp trên trace thật (online evaluation): gắn Faithfulness / Answer Relevancy / Context Precision vào Scores của trace.

Khác với `eval-rag` (chạy trên bộ câu hỏi có đáp án chuẩn), ở đây chỉ dùng các chỉ số KHÔNG cần đáp án chuẩn:
    faithfulness       câu trả lời có bám các đoạn tài liệu/kết quả tool không
    answer_relevancy   câu trả lời có đúng trọng tâm câu hỏi không
    context_precision  các đoạn tìm về có hữu ích cho câu hỏi không (biến thể theo câu hỏi, có xếp hạng)
Context Recall CẦN đáp án chuẩn nên không thể chấm trên câu hỏi thật; muốn có hãy dùng `eval-rag`.

Bật bằng biến môi trường (mặc định TẮT vì mỗi mẫu tốn ~3 lời gọi LLM):
    ONLINE_EVAL_RATE=0.1      tỉ lệ lượt hỏi được chấm (0..1), chọn ngẫu nhiên
    ONLINE_EVAL_MODEL=...     model làm giám khảo (mặc định FAST_MODEL)
Chạy ở luồng nền, mỗi lúc chỉ chấm một mẫu (mẫu khác tới lúc đang bận sẽ bị bỏ qua) nên không làm chậm câu trả lời.
Điểm được ghi vào Langfuse (mục Scores) và vào runs/online_eval.jsonl.
"""
from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from pathlib import Path

from .rag_eval import Judge, push_scores_to_langfuse

log = logging.getLogger(__name__)
_busy = threading.Semaphore(1)
EVAL_ROUTES = {"rag", "plan", "agent"}


def tool_texts(events: list[dict]) -> list[str]:
    return [f"[tool {e.get('name')}] {e.get('result')}" for e in events if e.get("kind") == "tool" and e.get("result")]


def run_online_eval(llm, model: str | None, question: str, answer: str, contexts: list[str], extra_contexts: list[str] | None = None) -> dict[str, float]:
    judge = Judge(llm, model)
    scores: dict[str, float] = {}
    for name, fn in (("faithfulness", lambda: judge.faithfulness(answer, contexts + (extra_contexts or []))),
                     ("answer_relevancy", lambda: judge.answer_relevancy_only(question, answer)),
                     ("context_precision", lambda: judge.context_precision_for_question(question, contexts))):
        try:
            v = fn()
        except Exception as e:  # noqa: BLE001 - một chỉ số lỗi không làm mất các chỉ số còn lại
            log.warning("[online-eval] %s lỗi: %s", name, type(e).__name__)
            continue
        if v is not None:
            scores[name] = round(float(v), 3)
    return scores


def schedule(app, question: str, answer: str, route: str, evidence, tracer, *, sync: bool = False, rate: float | None = None) -> bool:
    """Quyết định có chấm lượt này không; nếu có thì chạy nền. Trả True nếu đã lên lịch."""
    try:
        rate = float(os.getenv("ONLINE_EVAL_RATE", "0") or 0) if rate is None else rate
        if rate <= 0 or route not in EVAL_ROUTES or not answer or random.random() >= rate:
            return False
        contexts = [it.passage.text for it in evidence.items()]
        if not contexts or not _busy.acquire(blocking=False):
            return False
    except Exception:  # noqa: BLE001
        return False
    llm = getattr(app, "_base_llm", app.llm)
    model = os.getenv("ONLINE_EVAL_MODEL") or app.s.fast_model
    extra, trace_id, trace_dir = tool_texts(tracer.events), tracer.trace_id, app.s.trace_dir

    def work() -> None:
        try:
            scores = run_online_eval(llm, model, question, answer, contexts, extra)
            if not scores:
                return
            push_scores_to_langfuse(trace_id, scores)
            Path(trace_dir).mkdir(parents=True, exist_ok=True)
            with (Path(trace_dir) / "online_eval.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "trace_id": trace_id, "route": route, "judge_model": model,
                                    "scores": scores}, ensure_ascii=False) + "\n")
        except Exception as e:  # noqa: BLE001
            log.warning("[online-eval] lỗi: %s", type(e).__name__)
        finally:
            _busy.release()

    if sync:
        work()
    else:
        threading.Thread(target=work, daemon=True, name="online-eval").start()
    return True
