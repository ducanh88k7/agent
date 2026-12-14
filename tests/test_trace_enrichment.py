import json
import pytest

import agentic_rag.observability as obs
from agentic_rag.llm.mock import MockLLM, reply, tool_calls
from agentic_rag.llm.traced import TracedLLM
from agentic_rag.observability import Tracer, _clip

R = "You are the ROUTER of an assistant for: tra cứu q"


class FakeSpan:
    def end(self):
        pass


class FakeOtel:
    def __init__(self):
        self.attrs = {}

    def set_attribute(self, k, v):
        self.attrs[k] = v


class FakeRoot:
    def __init__(self):
        self.calls, self.updates, self._otel_span = [], [], FakeOtel()

    def start_observation(self, **kw):
        self.calls.append(kw)
        return FakeSpan()

    def update(self, **kw):
        self.updates.append(kw)


@pytest.fixture()
def tracer(monkeypatch):
    for k in ("TRACE_CONTENT", "TRACE_LLM_IO", "TRACE_SPAN_NAMES", "TRACE_IO_MAX"):
        monkeypatch.delenv(k, raising=False)
    # M0-004: mặc định an toàn là TẮT content; test cũ bật rõ ràng để kiểm tra hành vi hiển thị.
    monkeypatch.setenv("TRACE_CONTENT", "1")
    monkeypatch.setenv("TRACE_LLM_IO", "1")
    monkeypatch.setattr(obs, "_LANGFUSE_V3", True)
    monkeypatch.setattr(obs, "_LANGFUSE_V2", False)
    t = Tracer()
    t._root = FakeRoot()
    return t


def test_spans_get_readable_names_roles_and_default_io(tracer):
    tracer.event("llm_call", label="step:s1#2", model="m", ms=2000, tokens_in=100, tokens_out=40, tool_calls=["calculate"])
    tracer.event("tool", name="calculate", args={"expression": "16*520000"}, ok=True, ms=5, result="8320000")
    tracer.event("retrieve", query="học phí CNTT", found=4, best=0.8, reranked=[["a:p1", 0.8], ["a:p2", 0.5]])
    tracer.event("step", id="s1", status="ok", tool_calls=1, answer="8.320.000đ")
    llm, tool, ret, step = tracer._root.calls
    assert llm["name"] == "llm_call · step:s1#2" and llm["metadata"]["vong"] == "2" and "Bước s1" in llm["metadata"]["vai_tro"]
    assert llm["metadata"]["token_ra_moi_giay"] == 20.0 and llm["metadata"]["kind"] == "llm_call" and llm["metadata"]["thu_tu"] == 1
    assert tool["name"] == "tool · calculate" and tool["metadata"]["nhom"] == "step:s1"          # tool được gán về đúng bước
    assert tool["input"] == {"expression": "16*520000"} and tool["output"] == "8320000"
    assert ret["name"] == "retrieve · 4 đoạn" and ret["input"] == "học phí CNTT" and ret["output"]["top"][0] == {"id": "a:p1", "diem": 0.8}
    assert step["name"] == "step · s1 · ok" and step["input"] == "bước s1" and step["output"] == "8.320.000đ"


def test_privacy_switches_and_plain_names(tracer, monkeypatch):
    monkeypatch.setenv("TRACE_LLM_IO", "0")
    tracer.event("llm_call", label="agent#1", model="m", input={"x": 1}, output={"y": 2})
    tracer.event("tool", name="t", args={"a": 1}, result="r", ok=True)
    assert "input" not in tracer._root.calls[0] and tracer._root.calls[1]["input"] == {"a": 1}      # prompt LLM tắt, tool vẫn giữ
    monkeypatch.setenv("TRACE_CONTENT", "0")
    tracer.event("tool", name="t", args={"a": 1}, result="r", ok=True)
    assert "input" not in tracer._root.calls[2] and "output" not in tracer._root.calls[2]
    monkeypatch.setenv("TRACE_CONTENT", "1"); monkeypatch.setenv("TRACE_SPAN_NAMES", "plain")
    tracer.event("route", route="rag")
    assert tracer._root.calls[3]["name"] == "route"


def test_clip_limits_size_and_stringifies_odd_objects(monkeypatch):
    assert _clip("x" * 50, 10).startswith("x" * 10 + "…") and "còn 40" in _clip("x" * 50, 10)
    assert _clip({"a": ["y" * 20] * 40}, 5)["a"].__len__() == 30 and _clip(object(), 100).startswith("<object")
    monkeypatch.setenv("TRACE_IO_MAX", "8")
    assert len(_clip("z" * 100)) < 60


def test_traced_llm_records_prompt_and_response(tracer):
    llm = TracedLLM(MockLLM([tool_calls(("calculate", {"expression": "1+1"})), reply("Xin chào các bạn")]), tracer)
    from agentic_rag.llm.base import Message
    llm.chat([Message("user", "tính 1+1")], system=R, model="m", trace_label="agent#1")
    "".join(llm.chat_stream([Message("user", "chào")], system="Bạn là trợ lý", model="m"))
    chat_span, stream_span = tracer._root.calls
    assert chat_span["input"]["system"] == R and chat_span["input"]["messages"][0]["content"] == "tính 1+1"
    assert chat_span["output"]["tool_calls"] == [{"name": "calculate", "arguments": {"expression": "1+1"}}]
    assert stream_span["output"]["text"] == "Xin chào các bạn" and stream_span["metadata"]["stream"] is True


def test_root_gets_flow_summary_tags_and_identity(tracer):
    tracer.set_identity(user_id="SV001", session_id="sess-1")
    tracer.event("llm_call", label=R, model="m", ms=1000, json=True, tokens_in=10, tokens_out=5)
    tracer.event("llm_call", label="step:s1#1", model="m", ms=3000, tool_calls=["search_documents"], retries=2)
    tracer.event("tool", name="search_documents", args={"q": "x"}, ok=True, ms=40, result="r")
    tracer.set_meta(route="plan", warnings=["w"], cost_usd=0.01)
    meta = tracer._root.updates[-1]["metadata"]
    assert meta["route"] == "plan" and meta["trace_id"] == tracer.trace_id
    lg = meta["luong"]
    assert lg["so_loi_goi_llm"] == 2 and lg["so_lan_goi_tool"] == 1 and lg["llm_theo_vai_tro"] == {"router": 1, "step:s1": 1}
    assert lg["tool_theo_ten"] == {"search_documents": 1} and lg["tong_retry"] == 2 and lg["loi_goi_cham_nhat"] == {"nhan": "step:s1#1", "ms": 3000}
    a = tracer._root._otel_span.attrs
    assert a["user.id"] != "SV001" and a["session.id"] != "sess-1" and set(a["langfuse.trace.tags"]) == {"route:plan", "co_canh_bao"}


def test_orchestrator_sets_identity(make_app, monkeypatch):
    seen = {}
    orig = Tracer.set_identity
    monkeypatch.setattr(Tracer, "set_identity", lambda self, **kw: (seen.update(kw), orig(self, **kw))[1])
    app, llm = make_app([reply("Chào bạn!")])
    from agentic_rag.agent.memory import Session
    s = Session(user_id="SV001", max_turns=6)
    app.ask("Xin chào", s, user_id="SV001")
    assert seen == {"user_id": "SV001", "session_id": s.id}


def test_content_lives_only_in_input_output_and_vanishes_when_disabled(tracer, monkeypatch):
    tracer.event("tool", name="get_student_record", args={"id": "SV001"}, ok=True, ms=3, result="điểm: 3.5")
    tracer.event("route", route="rag", reason="tra cứu", standalone="câu hỏi riêng tư", confidence=0.9)
    t, r = tracer._root.calls
    assert "result" not in t["metadata"] and "args" not in t["metadata"] and t["output"] == "điểm: 3.5"   # không lặp trong metadata
    assert "standalone" not in r["metadata"] and "reason" not in r["metadata"] and r["metadata"]["confidence"] == 0.9
    monkeypatch.setenv("TRACE_CONTENT", "0")
    tracer.event("tool", name="get_student_record", args={"id": "SV001"}, ok=True, ms=3, result="điểm: 3.5")
    off = tracer._root.calls[2]
    assert "input" not in off and "output" not in off and "điểm" not in json.dumps(off, ensure_ascii=False) and off["metadata"]["ms"] == 3


def test_default_jsonl_trace_omits_plain_content_and_remote_metadata(tmp_path, monkeypatch):
    monkeypatch.delenv("TRACE_CONTENT", raising=False)
    monkeypatch.delenv("TRACE_LLM_IO", raising=False)
    t = Tracer(sink_dir=str(tmp_path))
    t._root = FakeRoot()
    t.set_identity(user_id="SV099", session_id="private-session-id")
    t.event("tool", name="get_student_record", args={"student_id": "SV099"}, ok=True,
            result="private phrase only in student record")
    t.event("route", route="rag", standalone="private route question", reason="private route reason")
    t.event("llm_call", label="router#1", input={"prompt": "private model prompt"},
            output={"text": "private model answer"}, error="ValueError: private provider details")
    t.set_meta(route="rag", warnings=["private generated warning"])
    remote = json.dumps(t._root.updates, ensure_ascii=False) + json.dumps(t._root._otel_span.attrs, ensure_ascii=False)
    assert "private generated warning" not in remote
    assert "SV099" not in remote and "private-session-id" not in remote
    t.flush()
    blob = (tmp_path / f"{t.trace_id}.jsonl").read_text(encoding="utf-8")
    assert all(value not in blob for value in (
        "private phrase only", "private route question", "private route reason",
        "private model prompt", "private model answer", "private provider details", "SV099",
    ))
    assert '"error": "ValueError"' in blob
