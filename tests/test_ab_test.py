import importlib.util
import json
import pathlib
import subprocess

import pytest

spec = importlib.util.spec_from_file_location("ab", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "ab_test.py")
ab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ab)


def _result(calls, secs, faith):
    rows = [{"q": f"q{i}", "route": "plan", "llm_calls": calls, "tool_calls": 6, "seconds": secs + i, "cost_usd": 0.001 * calls, "faithfulness": faith,
             "answer_correctness": 0.8, "context_recall": 1.0, "context_precision": 0.7, "answer_relevancy": 1.0} for i in range(8)]
    m = {k: rows[0][k] for k in ("faithfulness", "answer_correctness", "context_recall", "context_precision", "answer_relevancy")}
    return {"dataset": "d", "judge_model": "m", "judge_calls": 1, "n": 8, "n_errors": 0, "metrics": m, "by_route": {}, "rows": rows}


def test_parse_overrides_and_report_path():
    assert ab.parse_overrides(["STEP_MODE=auto", "CRITIC_MODE=off"]) == {"STEP_MODE": "auto", "CRITIC_MODE": "off"}
    with pytest.raises(ValueError):
        ab.parse_overrides(["khong-co-dau-bang"])
    assert str(ab.extract_report_path("abc\nĐã lưu báo cáo: runs\\eval\\rag_eval_1.json\n")) == "runs\\eval\\rag_eval_1.json"
    with pytest.raises(RuntimeError):
        ab.extract_report_path("không có gì")


def test_compare_shows_savings_and_flags_noise():
    a, b = _result(23, 100, 0.80), _result(8, 40, 0.80)
    text = ab.compare(a, b, "react", "auto")
    assert "Lời gọi LLM / câu" in text and "23.0" in text and "8.0" in text and "-65%" in text and "-58%" in text
    assert "Faithfulness" in text
    s = ab.summarize_run(a)
    assert s["llm_calls"] == 23 and s["seconds"] == pytest.approx(103.5) and s["p95_seconds"] == 107


def test_run_eval_forces_fair_settings_and_reads_report(tmp_path, monkeypatch):
    rep = tmp_path / "r.json"
    rep.write_text(json.dumps(_result(8, 40, 0.9)), encoding="utf-8")
    seen = {}

    def fake_run(cmd, env=None, **kw):
        seen["cmd"], seen["env"] = cmd, env
        return subprocess.CompletedProcess(cmd, 0, stdout=f"Đã lưu báo cáo: {rep}\n", stderr="")
    monkeypatch.setattr(ab.subprocess, "run", fake_run)
    monkeypatch.setenv("CACHE_MODE", "exact")                                     # môi trường người dùng đang bật cache...
    res = ab.run_eval({"STEP_MODE": "auto"}, ["--tags", "plan"], "B")
    assert res["n"] == 8 and seen["cmd"][-3:] == ["eval-rag", "--tags", "plan"] or "eval-rag" in seen["cmd"]
    e = seen["env"]
    assert e["STEP_MODE"] == "auto" and e["CACHE_MODE"] == "off" and e["ONLINE_EVAL_RATE"] == "0" and e["LLM_FALLBACK_MODEL"] == ""   # ...nhưng bị ép tắt
