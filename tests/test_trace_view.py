import json

from agentic_rag.trace_view import analyze, classify, load_events, main, render

R = "You are the ROUTER of an assistant for: tra cứu q"
P = "You are the PLANNER. Break the user's question i"
S = "You write the FINAL answer from the results of e"
C = "You are a strict REVIEWER of a draft answer. You"


def _llm(t, label, **kw):
    return {"t": t, "kind": "llm_call", "label": label, "model": "m", "ms": 1000, "tokens_in": 100, "tokens_out": 10, "json": False, **kw}


def _plan_trace():
    return [
        _llm(2.0, R, json=True), {"t": 2.0, "kind": "route", "route": "plan", "reason": "nhiều tác vụ"},
        _llm(4.0, P, json=True), {"t": 4.0, "kind": "plan", "steps": [{"id": "s1", "goal": "học phí CNTT"}, {"id": "s2", "goal": "học bổng"}]},
        _llm(6.0, "step:s1#1", tool_calls=["search_documents"]), {"t": 6.5, "kind": "tool", "name": "search_documents", "args": {"query": "học phí"}, "ok": True, "ms": 500, "result": "520.000"},
        _llm(8.0, "step:s1#2", tool_calls=["calculate"]), {"t": 8.1, "kind": "tool", "name": "calculate", "args": {"expression": "16*520000"}, "ok": True, "ms": 5, "result": "8320000"},
        _llm(10.0, "step:s1#3"), {"t": 10.0, "kind": "step", "id": "s1", "status": "ok", "tool_calls": 2, "answer": "8.320.000"},
        _llm(12.0, "step:s2#1", tool_calls=["search_documents"]), {"t": 12.5, "kind": "tool", "name": "search_documents", "args": {"query": "học phí"}, "ok": True, "ms": 400, "result": "x"},
        _llm(14.0, "step:s2#2"), {"t": 14.0, "kind": "step", "id": "s2", "status": "ok", "tool_calls": 1, "answer": "Giỏi 100%"},
        _llm(20.0, S, stream=True, ttft_ms=5500, tokens_in=0), _llm(23.0, C, json=True),
        {"t": 23.0, "kind": "check", "attempt": 0, "citation_issues": [], "critic": "pass"},
    ]


def test_classify_roles_from_labels():
    assert classify({"kind": "llm_call", "label": R})[0] == "router"
    assert classify({"kind": "llm_call", "label": P})[0] == "planner"
    assert classify({"kind": "llm_call", "label": "You are the PLANNER revising a plan after some s"})[0] == "replan"
    assert classify({"kind": "llm_call", "label": S})[0] == "synth" and classify({"kind": "llm_call", "label": C})[0] == "critic"
    assert classify({"kind": "llm_call", "label": "step:s2#3"})[0] == "step:s2"
    assert classify({"kind": "llm_call", "label": "agent#final"})[1].endswith("chốt câu trả lời (hết số bước)")
    assert classify({"kind": "llm_call", "label": "history-summary"})[0] == "summary"


def test_counts_match_the_trace_and_explain_the_formula():
    a = analyze(_plan_trace())
    assert a["llm_calls"] == 9 and a["tool_calls"] == 3
    assert a["roles"] == {"router": 1, "planner": 1, "step:s1": 3, "step:s2": 2, "synth": 1, "critic": 1}
    assert a["per_group_tools"] == {"step:s1": 2, "step:s2": 1}          # tool được gán đúng bước chứa nó
    text = render(_plan_trace())
    for k in ["route=plan • 9 lời gọi LLM • 3 lần gọi tool", "Router: phân loại", "Bước s1: vòng ReAct #2", "xin gọi tool: calculate", "Tool search_documents", "Vì sao nhiều lời gọi?",
              "step:s1    3 lời gọi LLM, 2 lần gọi tool", "Bước s1 xong: ok", "stream, chữ đầu sau 5500ms"]:
        assert k in text, k


def test_duplicate_tool_calls_are_flagged():
    ev = _plan_trace() + [{"t": 24.0, "kind": "tool", "name": "search_documents", "args": {"query": "học phí"}, "ok": True, "ms": 1, "result": "x"}] * 0
    ev.insert(7, {"t": 7.0, "kind": "tool", "name": "search_documents", "args": {"query": "học phí"}, "ok": True, "ms": 1, "result": "x"})
    assert any(d[1] == "search_documents" and d[3] >= 2 for d in analyze(ev)["duplicates"]) and "gọi lặp" in render(ev)


def test_old_llm_events_and_cli_entry(tmp_path):
    ev = [{"t": 1.0, "kind": "llm", "agent": "agent", "step": 1, "tokens_in": 5, "tokens_out": 2, "tool_calls": []}]
    assert analyze(ev)["llm_calls"] == 1
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in _plan_trace()), encoding="utf-8")
    assert len(load_events(p)) == len(_plan_trace()) and main([str(p), "--out", str(tmp_path / "o.txt")]) == 0
    assert "LUỒNG CHẠY" in (tmp_path / "o.txt").read_text(encoding="utf-8")


def test_resolve_accepts_short_id_and_langfuse_32_char_id(tmp_path):
    import pytest
    from agentic_rag.trace_view import langfuse_id_for, resolve_trace_file
    (tmp_path / "efee2a40da12.jsonl").write_text("{}", encoding="utf-8")
    (tmp_path / "leave_requests.jsonl").write_text("{}", encoding="utf-8")        # file jsonl khác trong cùng thư mục không gây nhầm
    assert langfuse_id_for("efee2a40da12") == "3d23dc5801391b30446ada97c1c5b35b"   # trùng Langfuse.create_trace_id(seed=...) (đã đối chiếu với langfuse 4.18)
    assert resolve_trace_file(tmp_path, "efee2a40da12").stem == "efee2a40da12"
    assert resolve_trace_file(tmp_path, "3d23dc5801391b30446ada97c1c5b35b").stem == "efee2a40da12"
    assert resolve_trace_file(tmp_path, "efee2a40da12.jsonl").stem == "efee2a40da12"
    with pytest.raises(FileNotFoundError) as e:
        resolve_trace_file(tmp_path, "d6ccb1df7eb95a714ab8c0cb19cdb545")
    assert "5 trace gần nhất" in str(e.value) and "efee2a40da12" in str(e.value)
