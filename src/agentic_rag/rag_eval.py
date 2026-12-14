"""Đánh giá RAG bằng LLM-as-judge: Context Precision, Context Recall, Faithfulness, Answer Relevancy (+ Answer Correctness).

Định nghĩa (theo tinh thần RAGAS, bản gọn dùng chính LLM của dự án làm giám khảo):
- context_precision : trong các đoạn tìm về, đoạn nào hữu ích để trả lời; tính theo thứ hạng (Average Precision).
- context_recall    : bao nhiêu ý của câu trả lời chuẩn được các đoạn tìm về chứa.
- faithfulness      : bao nhiêu khẳng định trong câu trả lời được ngữ cảnh ủng hộ (đo mức "bịa").
- answer_relevancy  : câu trả lời có đúng trọng tâm câu hỏi không (thang 1-5 chuẩn hóa về 0-1).
- answer_correctness: câu trả lời có khớp câu trả lời chuẩn không (thang 1-5 chuẩn hóa về 0-1).
- refusal_ok        : với câu KHÔNG có trong tài liệu, hệ thống có từ chối đúng không (True/False).

Định dạng dữ liệu (jsonl): {"q": "...", "ground_truth": "...", "answerable": true, "tags": ["rag", ...]}
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any

from .evaluation import load_jsonl
from .llm.base import complete_json

METRICS = ("context_precision", "context_recall", "faithfulness", "answer_relevancy", "answer_correctness")

_SYS = ("You are a strict, careful evaluator of a Vietnamese question-answering system. "
        "Judge ONLY from the texts provided; never use outside knowledge. Return ONLY valid JSON.")


def load_dataset(path: str | Path) -> list[dict]:
    return load_jsonl(path)


def _numbered(contexts: list[str]) -> str:
    return "\n\n".join(f"[{i}] {c}" for i, c in enumerate(contexts, 1)) or "(không có ngữ cảnh)"


def average_precision(flags: list[bool]) -> float:
    """Điểm hạng: trung bình precision@k tại các vị trí relevant. Đoạn hữu ích nằm càng trên đầu thì càng cao."""
    hits, total = 0, 0.0
    for k, rel in enumerate(flags, 1):
        if rel:
            hits += 1
            total += hits / k
    return total / hits if hits else 0.0


def _ratio(items: Any, key: str = "supported") -> float | None:
    if not isinstance(items, list) or not items:
        return None
    ok = sum(1 for it in items if isinstance(it, dict) and bool(it.get(key)))
    return ok / len(items)


def _scale(v: Any) -> float | None:
    try:
        return max(0.0, min(1.0, (float(v) - 1.0) / 4.0))
    except (TypeError, ValueError):
        return None


class Judge:
    """Giám khảo: mỗi chỉ số một lời gọi LLM nhỏ trả JSON. Đếm số lời gọi để biết chi phí/hạn mức."""

    def __init__(self, llm, model: str | None = None):
        self.llm, self.model, self.calls = llm, model, 0

    def _ask(self, prompt: str, max_tokens: int = 900) -> dict:
        self.calls += 1
        data, _ = complete_json(self.llm, system=_SYS, prompt=prompt, model=self.model, max_tokens=max_tokens)
        return data if isinstance(data, dict) else {}

    def context_precision(self, q: str, truth: str, contexts: list[str]) -> float | None:
        if not contexts:
            return 0.0
        d = self._ask(f"Question: {q}\n\nReference answer: {truth}\n\nContexts:\n{_numbered(contexts)}\n\n"
                      f"For EACH context in order, decide if it contains information useful for producing the reference answer. "
                      f'Return JSON: {{"relevant": [true|false, ... exactly {len(contexts)} items]}}')
        flags = d.get("relevant")
        if not isinstance(flags, list):
            return None
        flags = [bool(x) for x in flags][:len(contexts)] + [False] * max(0, len(contexts) - len(flags))
        return average_precision(flags)

    def context_precision_for_question(self, q: str, contexts: list[str]) -> float | None:
        """Biến thể KHÔNG cần đáp án chuẩn (dùng khi chấm trực tiếp trên trace thật): đoạn nào hữu ích để trả lời CÂU HỎI."""
        if not contexts:
            return 0.0
        d = self._ask(f"Question: {q}\n\nContexts:\n{_numbered(contexts)}\n\n"
                      f"For EACH context in order, decide if it contains information useful for answering the question. "
                      f'Return JSON: {{"relevant": [true|false, ... exactly {len(contexts)} items]}}')
        flags = d.get("relevant")
        if not isinstance(flags, list):
            return None
        flags = [bool(x) for x in flags][:len(contexts)] + [False] * max(0, len(contexts) - len(flags))
        return average_precision(flags)

    def answer_relevancy_only(self, q: str, answer: str) -> float | None:
        """Biến thể KHÔNG cần đáp án chuẩn: câu trả lời có đúng trọng tâm câu hỏi không (1-5 -> 0-1)."""
        d = self._ask(f"Question: {q}\n\nSystem answer: {answer}\n\nRate 1-5 how directly the answer addresses the question "
                      f'(ignore whether the facts are correct). Return JSON: {{"relevancy": 1-5}}', max_tokens=100)
        return _scale(d.get("relevancy"))

    def context_recall(self, truth: str, contexts: list[str]) -> float | None:
        d = self._ask(f"Reference answer: {truth}\n\nContexts:\n{_numbered(contexts)}\n\n"
                      f"Split the reference answer into short atomic statements. For each, say whether it can be found in / "
                      f'inferred from the contexts. Return JSON: {{"statements": [{{"text": "...", "supported": true|false}}]}}')
        return _ratio(d.get("statements"))

    def faithfulness(self, answer: str, contexts: list[str]) -> float | None:
        d = self._ask(f"Answer: {answer}\n\nContexts:\n{_numbered(contexts)}\n\n"
                      f"Split the answer into atomic FACTUAL claims (ignore greetings, citations like [S1], and refusals). "
                      f"For each claim say whether the contexts support it. "
                      f'Return JSON: {{"claims": [{{"text": "...", "supported": true|false}}]}}')
        return _ratio(d.get("claims"))

    def relevancy_correctness(self, q: str, truth: str, answer: str) -> tuple[float | None, float | None]:
        d = self._ask(f"Question: {q}\n\nReference answer: {truth}\n\nSystem answer: {answer}\n\n"
                      f"Rate 1-5: (a) relevancy = does the system answer directly address the question (ignore correctness); "
                      f"(b) correctness = does it agree with the reference answer on all key facts and numbers. "
                      f'Return JSON: {{"relevancy": 1-5, "correctness": 1-5}}', max_tokens=300)
        return _scale(d.get("relevancy")), _scale(d.get("correctness"))

    def refusal(self, q: str, answer: str) -> bool | None:
        d = self._ask(f"Question: {q}\n\nSystem answer: {answer}\n\nDoes the system answer clearly decline / say it has no information "
                      f'instead of inventing facts? Return JSON: {{"declines": true|false}}', max_tokens=100)
        v = d.get("declines")
        return bool(v) if v is not None else None


def collect_contexts(app, q: str) -> list[str]:
    res = app.pipeline.retrieve(q)
    return [p.text for p in res.passages]


def tool_contexts(events: list[dict]) -> list[str]:
    return [f"[tool {e.get('name')}] {e.get('result')}" for e in events if e.get("kind") == "tool" and e.get("result")]


def evaluate_row(app, judge: Judge, row: dict) -> dict:
    q, truth = row["q"], row.get("ground_truth", "")
    out: dict[str, Any] = {"q": q, "tags": row.get("tags", []), "answerable": row.get("answerable", True), "ground_truth": truth}
    t0 = time.monotonic()
    ans = app.ask(q)
    out.update(route=ans.route, answer=ans.text, trace_id=ans.trace_id, seconds=round(time.monotonic() - t0, 1),
               llm_calls=ans.usage.get("llm_calls"), tool_calls=ans.usage.get("tool_calls"), cost_usd=ans.usage.get("cost_usd"),
               tokens_in=ans.usage.get("input_tokens"), tokens_out=ans.usage.get("output_tokens"), warnings=ans.warnings)
    if ans.route == "error" or "llm_error" in ans.warnings or "internal_error" in ans.warnings:
        out["error"] = "pipeline_error"
        return out
    contexts = collect_contexts(app, q)
    out["contexts_n"] = len(contexts)
    out["contexts"] = [c[:500] for c in contexts[:8]]   # để báo cáo HTML cho thấy đoạn nào được tìm về (debug precision/recall)
    if not out["answerable"]:
        out["refusal_ok"] = judge.refusal(q, ans.text)
        return out
    out["context_precision"] = judge.context_precision(q, truth, contexts)
    out["context_recall"] = judge.context_recall(truth, contexts)
    out["faithfulness"] = judge.faithfulness(ans.text, contexts + tool_contexts(ans.events))
    out["answer_relevancy"], out["answer_correctness"] = judge.relevancy_correctness(q, truth, ans.text)
    return out


def _avg(values: list[float | None]) -> float | None:
    vs = [v for v in values if isinstance(v, (int, float))]
    return round(mean(vs), 3) if vs else None


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r.get("error")]
    metrics = {m: _avg([r.get(m) for r in ok]) for m in METRICS}
    refusals = [r["refusal_ok"] for r in ok if r.get("refusal_ok") is not None]
    metrics["refusal_accuracy"] = round(sum(refusals) / len(refusals), 3) if refusals else None
    by_route: dict[str, dict] = {}
    for route in sorted({r.get("route", "?") for r in ok}):
        sub = [r for r in ok if r.get("route") == route]
        by_route[route] = {"n": len(sub), **{m: _avg([r.get(m) for r in sub]) for m in ("faithfulness", "answer_correctness")}}
    return {"n": len(rows), "n_errors": len(rows) - len(ok), "metrics": metrics, "by_route": by_route}


def push_scores_to_langfuse(trace_id: str, scores: dict[str, float]) -> bool:
    """Gắn điểm vào trace trên Langfuse (mục Scores). Trả False nếu không có Langfuse/không cấu hình."""
    try:
        from langfuse import Langfuse
        lf = Langfuse()
        if hasattr(lf, "create_trace_id"):  # v3/v4: id trace Langfuse suy ra từ trace_id của mình
            tid = lf.create_trace_id(seed=trace_id)
            for k, v in scores.items():
                lf.create_score(trace_id=tid, name=k, value=float(v))
        else:  # v2
            for k, v in scores.items():
                lf.score(trace_id=trace_id, name=k, value=float(v))
        lf.flush()
        return True
    except Exception:  # noqa: BLE001
        return False


def run_rag_eval(app, path: str | Path, *, judge_model: str | None = None, limit: int | None = None,
                 tags: list[str] | None = None, push_langfuse: bool = False, progress=print) -> dict:
    rows_in = load_dataset(path)
    if tags:
        rows_in = [r for r in rows_in if set(tags) & set(r.get("tags", []))]
    if limit:
        rows_in = rows_in[:limit]
    judge = Judge(app.llm, judge_model or app.s.main_model)
    rows = []
    for i, row in enumerate(rows_in, 1):
        try:
            r = evaluate_row(app, judge, row)
        except Exception as e:  # noqa: BLE001 - một câu lỗi không làm hỏng cả lượt đánh giá
            r = {"q": row["q"], "tags": row.get("tags", []), "error": f"{type(e).__name__}: {e}"[:200]}
        rows.append(r)
        if push_langfuse and r.get("trace_id"):
            sc = {m: r[m] for m in METRICS if isinstance(r.get(m), (int, float))}
            if sc:
                push_scores_to_langfuse(r["trace_id"], sc)
        if progress:
            short = {m[:6]: (round(r[m], 2) if isinstance(r.get(m), (int, float)) else None) for m in METRICS}
            progress(f"[{i}/{len(rows_in)}] {r.get('route', '-'):<6} {r.get('error') or short} | {row['q'][:60]}")
    result = {"judge_model": judge.model, "judge_calls": judge.calls, "dataset": str(path), **summarize(rows), "rows": rows}
    return result


def save_report(result: dict, out_dir: str | Path = "runs/eval") -> Path:
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    p = Path(out_dir) / f"rag_eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    p.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def format_report(result: dict) -> str:
    m = result["metrics"]
    fmt = lambda v: "  n/a" if v is None else f"{v:5.2f}"  # noqa: E731
    lines = [f"RAG eval: n={result['n']} (lỗi={result['n_errors']}) | giám khảo={result['judge_model']} ({result['judge_calls']} lời gọi)",
             "-" * 52]
    names = {"context_precision": "Context Precision", "context_recall": "Context Recall", "faithfulness": "Faithfulness",
             "answer_relevancy": "Answer Relevancy", "answer_correctness": "Answer Correctness", "refusal_accuracy": "Refusal accuracy"}
    lines += [f"{names[k]:<20} {fmt(m.get(k))}" for k in names]
    if result.get("by_route"):
        lines.append("-" * 52)
        lines += [f"route {r:<6} n={v['n']:<3} faithfulness={fmt(v['faithfulness'])} correctness={fmt(v['answer_correctness'])}"
                  for r, v in result["by_route"].items()]
    return "\n".join(lines)
