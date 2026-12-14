"""Regression tests for M0 - FOUNDATION STABILIZATION."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date

import pytest

import agentic_rag.observability as obs
from agentic_rag.agent.evidence import EvidenceStore
from agentic_rag.agent.guardrails import Budget
from agentic_rag.llm.base import LLMResponse, Message, ToolCall, Usage, complete_json
from agentic_rag.llm.mock import MockLLM, json_reply, reply, tool_calls
from agentic_rag.llm.traced import TracedLLM
from agentic_rag.observability import Tracer
from agentic_rag.tools import ToolContext, build_registry


# ----------------------------- M0-001 -----------------------------
def test_no_legacy_imp_imports_in_source():
    # M0-001: imp removed; modules must import cleanly on Python 3.10+ without shim.
    import importlib
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "agentic_rag"
    bad = []
    pat = re.compile(r"^\s*(import\s+imp\b|from\s+imp\b|import\s+.+\bimp\b)")
    for py in root.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        if any(pat.search(line) for line in text.splitlines()):
            bad.append(str(py.relative_to(root.parent)))
    assert bad == []
    importlib.import_module("agentic_rag.llm.base")
    importlib.import_module("agentic_rag.retry")


# ----------------------------- M0-003 -----------------------------
class _NoUsageLLM:
    name = "nousage"
    default_model = "nousage-model"

    def chat(self, messages, **kw):
        return LLMResponse(text="ok")  # Usage default has calls=1 but zero tokens; missing provider detail is acceptable

    def chat_stream(self, messages, **kw):
        yield "ok"


def test_budget_tracks_actual_usage_and_provider_missing_usage():
    tracer = Tracer()
    budget = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=60)
    llm = TracedLLM(MockLLM([reply("xin chao")]), tracer, budget)
    llm.chat([Message("user", "hi")], system="sys")
    assert budget.llm_calls == 1
    assert budget.tokens == budget.usage.total
    assert budget.usage.input_tokens > 0 or budget.usage.output_tokens > 0
    # provider missing detailed usage should not crash and still count llm call
    tracer2 = Tracer()
    budget2 = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=60)
    llm2 = TracedLLM(_NoUsageLLM(), tracer2, budget2)
    resp = llm2.chat([Message("user", "hi")], system="sys")
    assert resp.text == "ok"
    assert budget2.llm_calls == 1
    assert budget2.tokens == budget2.usage.total > 0
    assert tracer2.usage_summary()["usage_estimated"] is True


def test_aggregated_json_usage_does_not_double_charge_traced_calls():
    tracer = Tracer()
    budget = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=60)
    llm = TracedLLM(MockLLM([reply("not json"), json_reply({"ok": True})]), tracer, budget)
    result, usage = complete_json(llm, system="router", prompt="question")
    assert result == {"ok": True}
    assert usage.calls == budget.llm_calls == 2
    assert budget.tokens == budget.usage.total == 250


class _StreamBoomLLM:
    name = "boom"
    default_model = "boom-model"

    def chat(self, messages, **kw):
        return LLMResponse(text="ok", usage=Usage(1, 1, 1))

    def chat_stream(self, messages, **kw):
        def gen():
            yield "chunk"
            raise RuntimeError("stream boom")
        return gen()


def test_stream_budget_charges_estimated_usage_on_exception():
    tracer = Tracer()
    budget = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=60)
    llm = TracedLLM(_StreamBoomLLM(), tracer, budget)
    with pytest.raises(RuntimeError, match="stream boom"):
        list(llm.chat_stream([Message("user", "hello")], system="sys"))
    assert budget.llm_calls == 1
    assert budget.tokens > 0
    ev = [e for e in tracer.events if e["kind"] == "llm_call"][-1]
    assert ev["estimated"] is True
    assert ev["error"] == "RuntimeError"  # giữ loại lỗi, bỏ chi tiết có thể chứa nội dung nhạy cảm


def test_stream_setup_exception_still_charges_estimated_usage():
    class _StreamSetupBoom(_NoUsageLLM):
        def chat_stream(self, messages, **kw):
            raise RuntimeError("stream setup boom")

    tracer = Tracer()
    budget = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=60)
    llm = TracedLLM(_StreamSetupBoom(), tracer, budget)
    with pytest.raises(RuntimeError, match="stream setup boom"):
        list(llm.chat_stream([Message("user", "hello")], system="sys"))
    assert budget.llm_calls == 1 and budget.tokens > 0
    ev = [e for e in tracer.events if e["kind"] == "llm_call"][-1]
    assert ev["estimated"] is True and ev["error"] == "RuntimeError"


def test_budget_exhausted_by_llm_calls_tokens_and_timeout():
    b_calls = Budget(max_llm_calls=1, max_tool_calls=10, max_tokens=10_000, timeout_s=60)
    b_calls.charge_llm(Usage(1, 1, 1))
    assert b_calls.exhausted() == "hết số lần gọi LLM"

    b_tokens = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=5, timeout_s=60)
    b_tokens.charge_llm(Usage(3, 3, 1))
    assert b_tokens.exhausted() == "hết ngân sách token"

    b_timeout = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=-1)
    assert b_timeout.exhausted() == "quá thời gian"


def test_traced_llm_rejects_call_after_call_limit_or_deadline():
    class _CountingLLM(_NoUsageLLM):
        def __init__(self):
            self.calls = 0

        def chat(self, messages, **kw):
            self.calls += 1
            return super().chat(messages, **kw)

    for budget in (
        Budget(max_llm_calls=0, max_tool_calls=10, max_tokens=1000, timeout_s=60),
        Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=1000, timeout_s=-1),
    ):
        inner = _CountingLLM()
        with pytest.raises(RuntimeError, match="LLM budget exhausted"):
            TracedLLM(inner, Tracer(), budget).chat([Message("user", "hello")])
        assert inner.calls == 0


def test_stream_timeout_after_provider_chunk_charges_partial_usage():
    import time

    class _SlowStream(_NoUsageLLM):
        def chat_stream(self, messages, **kw):
            def gen():
                time.sleep(0.02)
                yield "late chunk"
            return gen()

    tracer = Tracer()
    budget = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=0.001)
    llm = TracedLLM(_SlowStream(), tracer, budget)
    with pytest.raises(TimeoutError, match="request timeout"):
        list(llm.chat_stream([Message("user", "hello")], system="sys"))
    assert budget.llm_calls == 1 and budget.tokens > 0
    assert tracer.usage_summary()["usage_estimated"] is True


def test_traced_stream_reports_estimated_usage(make_app, monkeypatch, tmp_path):
    # End-to-end stream: usage should be present and marked estimated when provider gives no stream usage.
    app, _ = make_app([reply("Chào bạn!")], trace_dir=str(tmp_path / "runs"))
    events = list(app.ask_stream("Xin chào"))
    done = next(e for e in events if e.event == "done").data
    assert done["usage"]["llm_calls"] >= 1
    assert done["usage"]["usage_estimated"] is True


def test_stream_cancellation_still_charges_budget_and_records_trace():
    """Generator close/cancellation should still trigger TracedLLM finally: budget charged, trace recorded."""

    class _CancelLLM:
        name = "cancel"
        default_model = "cancel-model"

        def chat(self, messages, **kw):
            return LLMResponse(text="ok", usage=Usage(1, 1, 1))

        def chat_stream(self, messages, **kw):
            def gen():
                yield "chunk1"
                yield "chunk2"
            return gen()

    tracer = Tracer()
    budget = Budget(max_llm_calls=10, max_tool_calls=10, max_tokens=10_000, timeout_s=60)
    llm = TracedLLM(_CancelLLM(), tracer, budget)
    g = llm.chat_stream([Message("user", "hello")], system="sys")
    assert next(g) == "chunk1"
    g.close()  # cancellation
    assert budget.llm_calls == 1
    assert budget.tokens > 0
    ev = [e for e in tracer.events if e["kind"] == "llm_call"][-1]
    assert ev.get("estimated") is True
    assert ev.get("stream") is True


# ----------------------------- M0-004 -----------------------------
def test_trace_defaults_hide_content_and_redact_sensitive(tmp_path, monkeypatch):
    for k in ("TRACE_CONTENT", "TRACE_LLM_IO"):
        monkeypatch.delenv(k, raising=False)
    tracer = Tracer(sink_dir=str(tmp_path))
    secret = "sk-test-SECRET123"
    tracer.event(
        "tool", name="get_student_record",
        args={"student_id": "SV001", "api_key": secret, "password": "hunter2"},
        ok=True, result=f"email a@b.com phone 0912345678 Bearer abc.def {secret}",
    )
    # set_io is content-gated by default; should not persist raw secrets
    tracer.set_io(input=f"my password=hunter2 {secret}", output=f"Bearer abc.def {secret}")
    tracer.flush()
    rows = [json.loads(l) for l in (tmp_path / f"{tracer.trace_id}.jsonl").read_text(encoding="utf-8").splitlines()]
    blob = json.dumps(rows, ensure_ascii=False)
    assert "hunter2" not in blob
    assert "sk-test-SECRET123" not in blob
    assert "a@b.com" not in blob
    assert "0912345678" not in blob
    assert "abc.def" not in blob
    tool_ev = next(r for r in rows if r["kind"] == "tool")
    assert "args" not in tool_ev and "result" not in tool_ev
    # default-off: no raw IO persisted
    assert all("input" not in r and "output" not in r for r in rows)


def test_trace_content_opt_in_is_redacted(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACE_CONTENT", "1")
    monkeypatch.setenv("TRACE_LLM_IO", "1")
    tracer = Tracer(sink_dir=str(tmp_path))
    # Content IO is sent to Langfuse preview; verify payload is redacted before send.
    captured = []

    class FakeSpan:
        def end(self):
            return None

    class FakeRoot:
        def start_observation(self, **kw):
            captured.append(kw)
            return FakeSpan()

        def update(self, **kw):
            return None

    tracer._root = FakeRoot()
    obs._LANGFUSE_V3 = True
    obs._LANGFUSE_V2 = False
    tracer.event(
        "llm_call", label="router", model="m", ms=1, tokens_in=1, tokens_out=1,
        input={"system": "api_key=supersecret", "messages": []},
        output={"text": "Bearer tok123 email a@b.com sk-test-SECRET123"},
    )
    tracer.event("tool", name="get_student_record", args={"student_id": "SV123"}, result="Hồ sơ SV123")
    tracer.flush()
    blob = json.dumps(captured, ensure_ascii=False)
    assert "supersecret" not in blob
    assert "tok123" not in blob
    assert "a@b.com" not in blob
    assert "sk-test-SECRET123" not in blob
    assert "SV123" not in blob
    assert "<redacted" in blob
