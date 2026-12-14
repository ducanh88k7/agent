from types import SimpleNamespace

import pytest

from agentic_rag.agent.fast_steps import run_fast_step, step_mode
from agentic_rag.agent.guardrails import Budget
from agentic_rag.llm.mock import json_reply, reply, tool_calls
from agentic_rag.tools.base import Tool, ToolRegistry, ToolResult

ROUTE = json_reply({"route": "plan", "standalone_question": "Học phí 16 tín chỉ CNTT?", "reason": "t", "confidence": 0.9})
PLAN = json_reply({"steps": [
    {"id": "s1", "goal": "tra học phí một tín chỉ ngành CNTT", "tool_hint": "search_documents"},
    {"id": "s2", "goal": "tra mức học bổng loại Giỏi", "tool_hint": "search_documents"},
    {"id": "s3", "goal": "tính học phí 16 tín chỉ", "depends_on": ["s1"], "tool_hint": "calculate"}]})
PASS = json_reply({"verdict": "pass", "grounded": True, "complete": True, "issues": [], "feedback": ""})
SUBMIT = lambda a: (lambda m, s, t: tool_calls(("submit_result", {"status": "ok", "answer": a})))  # noqa: E731
SYNTH = reply("Học phí 16 tín chỉ CNTT là 8.320.000đ [S1].")


def _react_script():
    return [ROUTE, PLAN,
            tool_calls(("search_documents", {"query": "học phí CNTT"})), SUBMIT("520.000đ/tín chỉ [S1]"),
            tool_calls(("search_documents", {"query": "học bổng Giỏi"})), SUBMIT("Giỏi 100% [S2]"),
            tool_calls(("calculate", {"expression": "16*520000"})), SUBMIT("8.320.000"), SYNTH, PASS]


def _auto_script():
    return [ROUTE, PLAN, tool_calls(("calculate", {"expression": "16*520000"})), SYNTH, PASS]


def test_step_mode_defaults_to_react(monkeypatch):
    monkeypatch.delenv("STEP_MODE", raising=False)
    assert step_mode() == "react"
    monkeypatch.setenv("STEP_MODE", "bậy bạ")
    assert step_mode() == "react"
    monkeypatch.setenv("STEP_MODE", "AUTO")
    assert step_mode() == "auto"


def test_auto_mode_uses_far_fewer_llm_calls_than_react(make_app, monkeypatch):
    monkeypatch.setenv("STEP_MODE", "react")
    app, llm_r = make_app(_react_script())
    a_r = app.ask("Học phí 16 tín chỉ CNTT?")
    monkeypatch.setenv("STEP_MODE", "auto")
    app, llm_a = make_app(_auto_script())
    a_a = app.ask("Học phí 16 tín chỉ CNTT?")
    assert len(llm_r.calls) == 10 and len(llm_a.calls) == 5                       # 3 bước: 2+2+2 lời gọi ReAct  ->  0+0+1
    assert a_r.route == a_a.route == "plan" and "8.320.000" in a_a.text
    modes_r = [e["mode"] for e in a_r.events if e["kind"] == "step"]
    modes_a = [e["mode"] for e in a_a.events if e["kind"] == "step"]
    assert modes_r == ["react"] * 3 and modes_a == ["direct", "direct", "oneshot"]
    llm_a.assert_done()


def test_direct_step_searches_with_the_goal_and_registers_evidence(make_app, monkeypatch):
    monkeypatch.setenv("STEP_MODE", "auto")
    monkeypatch.setenv("TRACE_CONTENT", "1")  # test payload semantics with the explicit trace-content opt-in
    app, llm = make_app(_auto_script())
    a = app.ask("Học phí 16 tín chỉ CNTT?")
    tools = [e for e in a.events if e["kind"] == "tool"]
    assert [t["name"] for t in tools] == ["search_documents", "search_documents", "calculate"]
    assert tools[0]["args"] == {"query": "tra học phí một tín chỉ ngành CNTT"}       # tham số tìm kiếm = goal của bước, không tốn LLM
    assert "8.320.000" in tools[2]["result"] and a.usage["tool_calls"] == 3
    assert a.sources                                                                   # bằng chứng đã đăng ký => trích dẫn [S#] vẫn hoạt động


def _executor(tool, llm=None):
    s = SimpleNamespace(max_tool_chars=6000, domain="d", main_model="m", max_output_tokens=100)
    return SimpleNamespace(tools=ToolRegistry([tool]), tracer=SimpleNamespace(event=lambda *a, **k: None, _cur_group=None), s=s, llm=llm)


def _budget(settings):
    return Budget.from_settings(settings)


def test_write_and_unknown_tools_never_take_the_fast_path(settings):
    ctx = SimpleNamespace(today=__import__("datetime").date(2026, 1, 1))
    write = Tool("submit_leave_request", "d", {"type": "object", "properties": {}}, lambda a, c: "x", read_only=False, requires_confirmation=True)
    step = SimpleNamespace(id="s1", goal="xin bảo lưu", depends_on=[], tool_hint="submit_leave_request")
    assert run_fast_step(_executor(write), step, "u", ctx, _budget(settings)) is None
    step.tool_hint = "tool_khong_ton_tai"
    assert run_fast_step(_executor(write), step, "u", ctx, _budget(settings)) is None
    step.tool_hint = None
    assert run_fast_step(_executor(write), step, "u", ctx, _budget(settings)) is None


def test_not_found_marks_step_insufficient_and_tool_error_falls_back_to_react(settings):
    ctx = SimpleNamespace(today=__import__("datetime").date(2026, 1, 1))
    nf = Tool("search_documents", "d", {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
              lambda a, c: ToolResult(True, "Không tìm thấy đoạn nào đủ liên quan."))
    step = SimpleNamespace(id="s1", goal="điều không có", depends_on=[], tool_hint="search_documents")
    r = run_fast_step(_executor(nf), step, "u", ctx, _budget(settings))
    assert r.status == "insufficient"                                                  # để planner có thể replan
    bad = Tool("search_documents", "d", {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
               lambda a, c: ToolResult(False, "lỗi hệ thống"))
    assert run_fast_step(_executor(bad), step, "u", ctx, _budget(settings)) is None            # lỗi tool => ReAct xử lý
    step.depends_on = ["s0"]
    assert run_fast_step(_executor(nf), step, "u", ctx, _budget(settings)) is None             # bước có phụ thuộc: ReAct quyết định truy vấn
