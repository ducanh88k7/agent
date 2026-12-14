import json
from pathlib import Path

import agentic_rag.agent.orchestrator as orch
import agentic_rag.online_eval as oe
from agentic_rag.llm.mock import json_reply, reply


def _smart(messages, system, tools):
    prompt = messages[-1].content if messages else ""
    if "ROUTER" in system:
        return json_reply({"route": "rag", "standalone_question": "Hạn nộp đơn bảo lưu kết quả học tập là khi nào?", "reason": "t", "confidence": 0.9})
    if "evaluator" in system:
        if "FACTUAL claims" in prompt:
            return json_reply({"claims": [{"text": "a", "supported": True}, {"text": "b", "supported": False}]})
        if "directly the answer addresses" in prompt or "directly addresses" in prompt or "Rate 1-5" in prompt:
            return json_reply({"relevancy": 5})
        return json_reply({"relevant": [True, False, False, False, False]})
    return reply("Sinh viên phải nộp đơn trước ít nhất 2 tuần (14 ngày) [S1].")


def test_run_online_eval_returns_three_reference_free_scores(make_app):
    app, llm = make_app([_smart] * 10)
    sc = oe.run_online_eval(llm, "m", "Hạn nộp đơn?", "Trước 14 ngày [S1].", ["đoạn 1", "đoạn 2"])
    assert sc == {"faithfulness": 0.5, "answer_relevancy": 1.0, "context_precision": 1.0}      # không có context_recall (cần đáp án chuẩn)


def test_scores_are_pushed_to_langfuse_and_logged(make_app, monkeypatch, settings):
    pushed = {}
    monkeypatch.setattr(oe, "push_scores_to_langfuse", lambda tid, sc: pushed.update(tid=tid, scores=sc) or True)
    monkeypatch.setenv("ONLINE_EVAL_RATE", "1")
    monkeypatch.setattr(orch, "schedule_online_eval", lambda *a, **k: oe.schedule(*a, sync=True, **k))
    app, llm = make_app([_smart] * 20)
    a = app.ask("Hạn nộp đơn bảo lưu là khi nào?")
    assert a.route == "rag" and set(pushed["scores"]) == {"faithfulness", "answer_relevancy", "context_precision"} and pushed["tid"] == a.trace_id
    line = json.loads(Path(settings.trace_dir, "online_eval.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert line["trace_id"] == a.trace_id and line["scores"]["faithfulness"] == 0.5


def test_sampling_routes_and_busy_guard(make_app, monkeypatch):
    class Ev:
        def items(self):
            from types import SimpleNamespace
            return [SimpleNamespace(passage=SimpleNamespace(text="đoạn"))]
    class Tr:
        events, trace_id = [], "t1"
    app, llm = make_app([_smart] * 5)
    assert oe.schedule(app, "q", "a", "rag", Ev(), Tr(), rate=0) is False                    # tắt
    assert oe.schedule(app, "q", "a", "direct", Ev(), Tr(), rate=1) is False                 # route không có tài liệu để chấm
    assert oe.schedule(app, "q", "", "rag", Ev(), Tr(), rate=1) is False                     # câu trả lời rỗng
    assert oe._busy.acquire(blocking=False)
    try:
        assert oe.schedule(app, "q", "a", "rag", Ev(), Tr(), rate=1, sync=True) is False     # đang bận chấm mẫu khác => bỏ qua mẫu này
    finally:
        oe._busy.release()
