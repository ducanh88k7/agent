import json

from agentic_rag.agent.memory import Session, decode_turns, encode_turns
from agentic_rag.agent.summarizer import maybe_summarize
from agentic_rag.llm.fallback import FallbackLLM, last_fallback_model
from agentic_rag.llm.mock import MockLLM, json_reply, reply


def _boom(messages, system, tools):
    raise RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand")


def test_fallback_model_used_after_retries_are_exhausted():
    inner = MockLLM([_boom] * 4 + [reply("xin chào từ model dự phòng")])   # retry_call thử 4 lần rồi mới tới fallback
    llm = FallbackLLM(inner, "model-du-phong")
    r = llm.chat([], system="s", model="model-chinh")
    assert r.text.startswith("xin chào") and inner.calls[-1]["model"] == "model-du-phong" and len(inner.calls) == 5
    assert last_fallback_model() == "model-du-phong"


def test_hard_errors_are_not_masked_by_fallback():
    def hard(m, s, t):
        raise ValueError("API key sai")
    llm = FallbackLLM(MockLLM([hard]), "model-du-phong")
    try:
        llm.chat([], system="s", model="model-chinh")
        raise AssertionError("phải ném lỗi")
    except ValueError:
        pass


def test_no_fallback_when_primary_is_already_the_fallback_model():
    llm = FallbackLLM(MockLLM([_boom] * 4), "model-chinh")
    try:
        llm.chat([], system="s", model="model-chinh")
        raise AssertionError
    except RuntimeError:
        pass


def test_stream_falls_back_only_before_first_chunk():
    inner = MockLLM([_boom] * 1 + [reply("trả lời bằng model dự phòng")])
    out = "".join(FallbackLLM(inner, "fb").chat_stream([], system="s", model="main"))
    assert out == "trả lời bằng model dự phòng" and inner.calls[-1]["model"] == "fb"


def test_fallback_is_recorded_in_trace_and_cost(make_app, monkeypatch):
    app, llm = make_app([json_reply({"route": "direct", "standalone_question": "q", "reason": "t", "confidence": 1.0})])
    # bọc llm thật của app bằng FallbackLLM rồi chạy một request
    llm.script = [_boom] * 4 + [reply("Chào bạn!")]
    app.llm = FallbackLLM(llm, "model-du-phong")
    a = app.ask("Xin chào")
    spans = [e for e in a.events if e["kind"] == "llm_call"]
    assert spans and spans[-1].get("fallback_model") == "model-du-phong" and not a.warnings


# ------------------------------------------------------------------ tóm tắt hội thoại
def _long_session(n=6, size=400):
    s = Session(max_turns=6)
    for i in range(n):
        s.add_turn(f"Câu hỏi số {i} " + "x" * size, f"Trả lời số {i} " + "y" * size)
    return s


def test_summary_kicks_in_only_over_budget_and_keeps_recent_turns():
    s = _long_session()
    assert not maybe_summarize(MockLLM([]), type("S", (), {"fast_model": "m"})(), s, budget_tokens=10**6)   # dưới ngân sách: không làm gì
    llm = MockLLM([reply("Sinh viên học CNTT, đăng ký 16 tín chỉ.")])
    assert maybe_summarize(llm, type("S", (), {"fast_model": "m"})(), s, budget_tokens=200)
    assert s.summary.startswith("Sinh viên học CNTT") and len(s.turns) == 2
    h = s.history()
    assert h[0].role == "user" and "Tóm tắt" in h[0].content and "CNTT" in h[0].content and h[1].role == "assistant"
    assert h[2].content.startswith("Câu hỏi số 4")            # hai lượt gần nhất còn nguyên văn
    assert llm.calls[0]["model"] == "m"


def test_summary_falls_back_to_extractive_when_llm_fails():
    s = _long_session()
    assert maybe_summarize(MockLLM([_boom] * 4), type("S", (), {"fast_model": "m"})(), s, budget_tokens=200)
    assert "Hỏi: Câu hỏi số 0" in s.summary and len(s.turns) == 2


def test_summary_survives_postgres_encoding():
    s = _long_session(2, 5)
    s.summary = "Sinh viên ngành CNTT"
    turns, summary = decode_turns(json.loads(encode_turns(s)))
    assert summary == "Sinh viên ngành CNTT" and turns == [tuple(t) for t in s.turns]
    turns2, summary2 = decode_turns(json.loads(json.dumps([["q", "a"]])))   # dữ liệu cũ (chưa có summary) vẫn đọc được
    assert summary2 == "" and turns2 == [("q", "a")]


def test_orchestrator_compresses_long_conversation_and_remembers_early_fact(make_app, monkeypatch):
    monkeypatch.setenv("HISTORY_TOKEN_BUDGET", "300")
    route_direct = json_reply({"route": "direct", "standalone_question": "q", "reason": "t", "confidence": 1.0})
    s = Session(max_turns=6)
    script = []
    for i in range(3):
        script += [route_direct, reply("Ok " + "z" * 600)]
    script += [reply("Sinh viên học ngành CNTT.")]   # lần tóm tắt
    app, llm = make_app(script)
    app.ask("Mình học ngành CNTT nhé. " + "a" * 500, s)
    app.ask("Câu hai " + "b" * 500, s)
    app.ask("Câu ba " + "c" * 500, s)
    assert "CNTT" in s.summary and len(s.turns) == 2
    assert any("CNTT" in m.content for m in s.history())      # thông tin ở lượt 1 vẫn còn trong ngữ cảnh gửi cho LLM
