"""Mỗi lần gọi LLM phải thành đúng một span `llm_call` trong trace của request đó."""
import json
import threading
from pathlib import Path

from agentic_rag.llm.mock import json_reply, reply, tool_calls

ROUTE = lambda route, q="Q": json_reply({"route": route, "standalone_question": q, "reason": "t", "confidence": 0.9})
PASS = json_reply({"verdict": "pass", "grounded": True, "complete": True, "issues": [], "feedback": ""})


def _calls(events):
    return [e for e in events if e["kind"] == "llm_call"]


def test_every_llm_call_is_a_span_rag_route(make_app):
    app, llm = make_app([ROUTE("rag", "Nộp đơn bảo lưu trước bao lâu?"), reply("Ít nhất 2 tuần trước khi bắt đầu học kỳ [S1].")])
    a = app.ask("Nộp đơn bảo lưu trước bao lâu?")
    spans = _calls(a.events)
    assert len(spans) == len(llm.calls) == 2
    assert all("ms" in s and s["model"] for s in spans)
    assert spans[0]["json"] is True and spans[1]["json"] is False   # router (JSON) rồi câu trả lời


def test_agent_route_labels_and_tokens(make_app):
    app, llm = make_app([
        ROUTE("agent", "Hạn nộp đơn bảo lưu?"),
        tool_calls(("search_documents", {"query": "thời hạn nộp đơn bảo lưu"})),
        reply("Nộp trước ít nhất 2 tuần [S1]."),
        PASS])
    a = app.ask("Hạn nộp đơn bảo lưu?")
    spans = _calls(a.events)
    assert len(spans) == len(llm.calls)
    labels = [s["label"] for s in spans]
    assert any(l.endswith("#1") for l in labels) and any(l.endswith("#2") for l in labels)   # nhãn ReAct: <agent>#<bước>
    assert spans[1]["tool_calls"] == ["search_documents"] and spans[1]["tokens_in"] > 0
    assert not [e for e in a.events if e["kind"] == "llm"]            # span llm cũ đã được thay thế


def test_retries_are_recorded(make_app):
    def boom(messages, system, tools):
        raise RuntimeError("503 UNAVAILABLE model overloaded")
    app, llm = make_app([boom, boom, reply("Chào bạn!")])
    a = app.ask("Xin chào")
    spans = _calls(a.events)
    assert len(spans) == 1 and spans[0]["retries"] == 2


def test_error_is_recorded_and_not_swallowed(make_app):
    def hard(messages, system, tools):
        raise ValueError("lỗi cứng")
    app, llm = make_app([hard])
    a = app.ask("Xin chào")
    spans = _calls(a.events)
    assert spans and "ValueError" in spans[0]["error"]
    assert "llm_error" in a.warnings or "internal_error" in a.warnings


def test_stream_call_is_a_span_with_ttft(make_app, settings):
    app, llm = make_app([reply("Chào bạn! Mình có thể giúp gì?")])
    events = list(app.ask_stream("Xin chào"))
    done = next(e for e in events if e.event == "done").data
    lines = Path(settings.trace_dir, f"{done['trace_id']}.jsonl").read_text(encoding="utf-8").splitlines()
    spans = [json.loads(l) for l in lines if '"llm_call"' in l]
    assert len(spans) == 1 and spans[0]["stream"] is True and spans[0]["chunks"] > 0 and spans[0]["ttft_ms"] is not None


def test_concurrent_requests_do_not_mix_traces(make_app):
    app, llm = make_app([reply("Chào bạn A!"), reply("Chào bạn B!")])
    out = {}

    def run(name):
        out[name] = app.ask("Xin chào")
    ts = [threading.Thread(target=run, args=(n,)) for n in ("a", "b")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(_calls(out["a"].events)) == 1 and len(_calls(out["b"].events)) == 1
    assert out["a"].trace_id != out["b"].trace_id


def _spy_set_io(monkeypatch):
    from agentic_rag.observability import Tracer
    seen = {}
    orig = Tracer.set_io

    def spy(self, input=None, output=None):
        for k, v in (("input", input), ("output", output)):
            if v is not None:
                seen[k] = v
        return orig(self, input=input, output=output)
    monkeypatch.setattr(Tracer, "set_io", spy)
    return seen


def test_question_and_answer_are_attached_to_trace(make_app, monkeypatch):
    seen = _spy_set_io(monkeypatch)
    app, llm = make_app([reply("Chào bạn!")])
    a = app.ask("Xin chào")
    assert seen["input"] == "Xin chào" and seen["output"] == a.text


def test_question_and_answer_are_attached_in_stream(make_app, monkeypatch):
    seen = _spy_set_io(monkeypatch)
    app, llm = make_app([reply("Chào bạn! Mình giúp được gì?")])
    events = list(app.ask_stream("Xin chào"))
    done = next(e for e in events if e.event == "done").data
    assert seen["input"] == "Xin chào" and seen["output"] == done["answer"]


def test_done_event_exposes_langfuse_trace_id_key(make_app):
    app, llm = make_app([reply("Chào bạn! Mình giúp được gì?")])
    done = next(e for e in app.ask_stream("Xin chào") if e.event == "done").data
    assert "langfuse_trace_id" in done and done["trace_id"]      # None khi Langfuse tắt; giao diện dùng nó để mở đúng trace
