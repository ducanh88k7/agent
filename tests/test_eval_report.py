import json

from agentic_rag.eval_report import build_payload, main, render_html, write_html


def _row(q, route="rag", **sc):
    return {"q": q, "tags": ["rag"], "route": route, "answer": "a", "ground_truth": "g", "contexts": ["đoạn 1"], "seconds": 2.0,
            "llm_calls": 2, "context_precision": 0.8, "context_recall": 1.0, "faithfulness": 0.9, "answer_relevancy": 1.0,
            "answer_correctness": 0.75, **sc}


def _result(rows):
    return {"dataset": "x.jsonl", "judge_model": "m", "judge_calls": 9, "n": len(rows), "n_errors": 0, "by_route": {"rag": {"n": len(rows), "faithfulness": 0.9, "answer_correctness": 0.75}}, "rows": rows}


def test_payload_has_mean_and_standard_error():
    res = _result([_row("q1", faithfulness=0.5), _row("q2", faithfulness=1.0), _row("q3", faithfulness=0.75)])
    m = build_payload(res)["metrics"]["faithfulness"]
    assert abs(m["mean"] - 0.75) < 1e-9 and m["n"] == 3 and 0.1 < m["se"] < 0.2


def test_compare_marks_noise_vs_real_change():
    old = _result([_row(f"q{i}", faithfulness=0.5 + 0.02 * (i % 3)) for i in range(10)])
    small = _result([_row(f"q{i}", faithfulness=0.51 + 0.02 * (i % 3)) for i in range(10)])
    big = _result([_row(f"q{i}", faithfulness=0.9 + 0.01 * (i % 3)) for i in range(10)])
    assert build_payload(small, old)["metrics"]["faithfulness"]["significant"] is False
    p = build_payload(big, old)["metrics"]["faithfulness"]
    assert p["significant"] is True and p["delta"] > 0.3


def test_html_is_self_contained_and_escapes_script_tags(tmp_path):
    res = _result([_row("câu </script><b>x</b>")])
    html = render_html(res)
    assert "Báo cáo đánh giá RAG" in html and "</script><b>" not in html.split("const D = ")[1].split(";\nconst NAMES")[0]
    out = write_html(res, tmp_path / "r.html")
    assert out.exists() and "http://" not in out.read_text(encoding="utf-8").replace("http://www.w3.org", "")   # không tải tài nguyên ngoài


def test_cli_entrypoint(tmp_path):
    rp = tmp_path / "r.json"
    rp.write_text(json.dumps(_result([_row("q1")])), encoding="utf-8")
    assert main([str(rp)]) == 0 and (tmp_path / "r.html").exists()
