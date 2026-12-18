import importlib.util
import pathlib

from fastapi.testclient import TestClient

import agentic_rag.app as api
from agentic_rag.factory import build_app
from agentic_rag.llm.mock import MockLLM, reply

spec = importlib.util.spec_from_file_location("bench", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "bench.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def test_parse_sse_and_percentile():
    lines = ["event: token", 'data: {"chunk": "a"}', "", "event: done", 'data: {"answer": "a"}', ""]
    assert list(bench.parse_sse(lines)) == [("token", {"chunk": "a"}), ("done", {"answer": "a"})]
    assert bench.percentile([1, 2, 3, 4, 5], 50) == 3 and bench.percentile([], 95) is None
    assert abs(bench.percentile([10, 20], 95) - 19.5) < 1e-9


def test_run_one_against_the_real_sse_endpoint(settings, monkeypatch, pipeline, bearer_headers):
    monkeypatch.setattr(api, "_engine", build_app(settings, llm=MockLLM([reply("Chào bạn! Mình giúp được gì?")] * 3), pipeline=pipeline))
    c = TestClient(api.app)
    r = bench.run_one(c, "Xin chào", bearer_headers())
    assert r["ok"] and r["ttft_s"] is not None and r["total_s"] >= r["ttft_s"] and r["route"] == "direct"
    s = bench.summarize([r, {"ok": False, "q": "x", "ttft_s": None, "error": "HTTP 500"}], wall_s=2.0)
    assert s["ok"] == 1 and s["errors"] == 1 and s["throughput_rps"] == 0.5 and s["routes"] == {"direct": 1}
