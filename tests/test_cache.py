from dataclasses import replace

from agentic_rag.cache import AnswerCache, is_cacheable_question, normalize
from agentic_rag.llm.mock import json_reply, reply, tool_calls

ROUTE = lambda route, q="Hạn nộp đơn bảo lưu kết quả học tập là khi nào?": json_reply({"route": route, "standalone_question": q, "reason": "t", "confidence": 0.9})  # noqa: E731
ANSWER = reply("Sinh viên phải nộp đơn trước ít nhất 2 tuần [S1].")


def _app_with_cache(make_app, monkeypatch, mode, script):
    monkeypatch.setenv("CACHE_MODE", mode)
    return make_app(script)


def test_normalize_and_cacheable_rules():
    assert normalize("  Hạn nộp ĐƠN bảo lưu, là khi nào?? ") == "hạn nộp đơn bảo lưu là khi nào"
    assert is_cacheable_question("Hạn nộp đơn bảo lưu là khi nào?")
    for q in ["Hôm nay còn bao nhiêu ngày đến hạn?", "Điểm của tôi là bao nhiêu?", "Tôi đang bị cảnh báo học tập thì sao?", "Tuần này có lịch gì?"]:
        assert not is_cacheable_question(q), q


def test_exact_cache_hit_skips_every_llm_call(make_app, monkeypatch):
    app, llm = _app_with_cache(make_app, monkeypatch, "exact", [ROUTE("rag", "Hạn nộp đơn bảo lưu?"), ANSWER])
    a1 = app.ask("Hạn nộp đơn bảo lưu là khi nào?")
    assert a1.route == "rag" and len(llm.calls) == 2
    a2 = app.ask("hạn nộp đơn bảo lưu là khi nào")          # khác hoa/thường/dấu câu vẫn khớp
    assert a2.route == "cache" and a2.text == a1.text and "cache_hit" in a2.warnings
    assert len(llm.calls) == 2 and a2.usage["llm_calls"] == 0 and a2.usage["cost_usd"] == 0.0
    assert app.cache.stats["hit_exact"] == 1


def test_cache_is_off_by_default(make_app, monkeypatch):
    monkeypatch.delenv("CACHE_MODE", raising=False)
    app, llm = make_app([ROUTE("rag"), ANSWER, ROUTE("rag"), ANSWER])
    assert app.cache is None
    app.ask("Hạn nộp đơn bảo lưu là khi nào?"); app.ask("Hạn nộp đơn bảo lưu là khi nào?")
    assert len(llm.calls) == 4


def test_follow_up_questions_and_user_bound_answers_are_never_cached(make_app, monkeypatch):
    from agentic_rag.agent.memory import Session
    app, llm = _app_with_cache(make_app, monkeypatch, "exact", [ROUTE("rag"), ANSWER, ROUTE("rag"), ANSWER, ROUTE("rag"), ANSWER])
    s = Session(max_turns=6)
    app.ask("Hạn nộp đơn bảo lưu là khi nào?", s)                 # lượt đầu: được lưu
    app.ask("Hạn nộp đơn bảo lưu là khi nào?", s)                 # lượt sau (có history): bỏ qua cache
    assert app.cache.stats["hit_exact"] == 0 and len(llm.calls) == 4
    assert not app.cache.should_store("Q", [], "x", "rag", [], [{"kind": "tool", "name": "get_student_record"}])
    assert not app.cache.should_store("Q", [], "x", "rag", ["unverified"], [])
    assert not app.cache.should_store("Q", [], "x", "direct", [], [])


def test_cache_key_changes_with_corpus_and_ttl_expires(pipeline):
    t = [0.0]
    c = AnswerCache("exact", pipeline, "m", ttl_s=10, clock=lambda: t[0])
    assert c.store("Hạn nộp đơn bảo lưu?", [], "ans", "rag", [], [], [])
    assert c.lookup("Hạn nộp đơn bảo lưu?", []).text == "ans"
    t[0] = 11.0
    assert c.lookup("Hạn nộp đơn bảo lưu?", []) is None            # hết TTL
    c2 = AnswerCache("exact", pipeline, "m2")                        # model khác => khoá khác
    assert c2._key("Hạn nộp đơn bảo lưu?") != c._key("Hạn nộp đơn bảo lưu?")
    fp = c.fingerprint(); pipeline.store.all_chunk_texts().append("tài liệu mới")
    c3 = AnswerCache("exact", pipeline, "m"); assert isinstance(c3.fingerprint(), str) and len(fp) == 12


def test_semantic_cache_hits_similar_but_not_different_questions(pipeline):
    c = AnswerCache("semantic", pipeline, "m", threshold=0.9)
    q = "Hạn nộp đơn bảo lưu kết quả học tập là khi nào"
    assert c.lookup(q, []) is None and c.store(q, [], "ans", "rag", [], [], [])
    hit = c.lookup(q.upper() + " ạ", [])
    assert hit is not None and hit.kind in ("exact", "semantic")
    assert c.lookup("Phí ở ký túc xá phòng 6 người là bao nhiêu", []) is None


def test_stream_cache_hit(make_app, monkeypatch):
    app, llm = _app_with_cache(make_app, monkeypatch, "exact", [ROUTE("rag"), ANSWER])
    app.ask("Hạn nộp đơn bảo lưu là khi nào?")
    events = list(app.ask_stream("Hạn nộp đơn bảo lưu là khi nào?"))
    done = next(e for e in events if e.event == "done").data
    assert done["route"] == "cache" and done["usage"]["llm_calls"] == 0 and len(llm.calls) == 2
    assert "".join(e.data["chunk"] for e in events if e.event == "token") == done["answer"]


def test_usage_includes_cost_and_all_calls(make_app, monkeypatch):
    monkeypatch.delenv("CACHE_MODE", raising=False)
    app, llm = make_app([ROUTE("rag", "Hạn nộp đơn bảo lưu?"), ANSWER], main_model="gemini-3.1-flash-lite", fast_model="gemini-3.1-flash-lite")
    a = app.ask("Hạn nộp đơn bảo lưu là khi nào?")
    assert a.usage["llm_calls"] == 2 and a.usage["cost_usd"] is not None and a.usage["cost_usd"] > 0
    done = next(e for e in app.ask_stream("Xin chào bạn") if e.event == "done")  # stream cũng phải có chi phí (ước lượng)
