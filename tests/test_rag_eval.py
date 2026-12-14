import json

from agentic_rag.llm.mock import json_reply, reply
from agentic_rag.rag_eval import (Judge, average_precision, format_report, load_dataset, run_rag_eval, save_report,
                                  summarize)


def test_average_precision_rewards_relevant_on_top():
    assert average_precision([True, False, True]) == (1 / 1 + 2 / 3) / 2
    assert average_precision([False, False, True]) < average_precision([True, False, False])
    assert average_precision([False, False]) == 0.0


def test_judge_metrics_from_scripted_replies(make_app):
    app, llm = make_app([
        json_reply({"relevant": [True, False, True]}),
        json_reply({"statements": [{"text": "a", "supported": True}, {"text": "b", "supported": False}]}),
        json_reply({"claims": [{"text": "x", "supported": True}, {"text": "y", "supported": True}, {"text": "z", "supported": False}]}),
        json_reply({"relevancy": 5, "correctness": 3}),
        json_reply({"declines": True}),
    ])
    j = Judge(llm, "mock")
    assert abs(j.context_precision("q", "t", ["c1", "c2", "c3"]) - (1 + 2 / 3) / 2) < 1e-9
    assert j.context_recall("t", ["c"]) == 0.5
    assert abs(j.faithfulness("ans", ["c"]) - 2 / 3) < 1e-9
    assert j.relevancy_correctness("q", "t", "a") == (1.0, 0.5)
    assert j.refusal("q", "a") is True
    assert j.calls == 5


def test_dataset_is_valid_and_grounded():
    rows = load_dataset("data/eval/rag_eval.jsonl")
    assert len(rows) >= 25
    assert all(r["q"] and "answerable" in r for r in rows)
    assert all(r["ground_truth"] for r in rows if r["answerable"])
    assert any(not r["answerable"] for r in rows)


def _smart(messages, system, tools):
    """LLM giả hiểu vai trò từ nội dung prompt: router / giám khảo / trả lời."""
    prompt = messages[-1].content if messages else ""
    if "ROUTER" in system:
        return json_reply({"route": "rag", "standalone_question": "q", "reason": "t", "confidence": 0.9})
    if "evaluator" in system:
        if "For EACH context" in prompt:
            return json_reply({"relevant": [True, True, False, False, False]})
        if "atomic statements" in prompt:
            return json_reply({"statements": [{"text": "s", "supported": True}]})
        if "FACTUAL claims" in prompt:
            return json_reply({"claims": [{"text": "c", "supported": True}, {"text": "d", "supported": False}]})
        if "Rate 1-5" in prompt:
            return json_reply({"relevancy": 5, "correctness": 4})
        return json_reply({"declines": True})
    return reply("Sinh viên phải nộp đơn trước ít nhất 2 tuần (14 ngày) [S1].")


def test_run_rag_eval_end_to_end_and_report(make_app, tmp_path):
    data = tmp_path / "d.jsonl"
    data.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [
        {"q": "Hạn nộp đơn bảo lưu là khi nào?", "ground_truth": "Trước ít nhất 14 ngày.", "answerable": True, "tags": ["rag"]},
        {"q": "Học phí ngành Y?", "ground_truth": "", "answerable": False, "tags": ["na"]},
    ]), encoding="utf-8")
    app, llm = make_app([_smart] * 40)
    res = run_rag_eval(app, data, progress=None)
    m = res["metrics"]
    assert res["n"] == 2 and res["n_errors"] == 0
    assert m["faithfulness"] == 0.5 and m["context_recall"] == 1.0 and m["answer_correctness"] == 0.75
    assert 0 < m["context_precision"] <= 1 and m["refusal_accuracy"] == 1.0
    assert res["judge_calls"] == 5          # 4 chỉ số cho câu có đáp án + 1 kiểm tra từ chối
    assert "Faithfulness" in format_report(res) and save_report(res, tmp_path).exists()
    assert len(run_rag_eval(app, data, tags=["na"], progress=None)["rows"]) == 1


def test_a_failing_row_does_not_break_the_run(make_app, tmp_path):
    data = tmp_path / "d.jsonl"
    data.write_text(json.dumps({"q": "Hạn nộp đơn bảo lưu?", "ground_truth": "14 ngày", "answerable": True}), encoding="utf-8")
    app, llm = make_app([])                 # MockLLM hết kịch bản -> lỗi ngay ở lần gọi đầu
    res = run_rag_eval(app, data, progress=None)
    assert res["n"] == 1 and (res["rows"][0].get("error") or res["n_errors"] == 1)
