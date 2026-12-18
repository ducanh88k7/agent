"""Benchmark API qua HTTP SSE: TTFT, tổng thời gian, token, chi phí; p50/p95 ở nhiều mức song song.

Ví dụ:
  python scripts/bench.py --url http://localhost:8000 --n 20 --concurrency 1 3
  # Set CAMPUSOPS_BEARER_TOKEN in the shell, then run:
  python scripts/bench.py --url https://ten-mien.com --file data/eval/rag_eval.jsonl --out runs/bench.json

Lưu ý: free tier giới hạn RPM của Gemini nên số liệu throughput khi dùng LLM thật phản ánh hạn mức chứ không phải sức chứa của ứng dụng.
Muốn đo riêng phần ứng dụng/truy xuất, chạy server với LLM_PROVIDER=mock (xem docs).
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def parse_sse(lines):
    """Gộp các dòng SSE thành (event, data) — mỗi sự kiện kết thúc bằng một dòng trống."""
    event, data = "message", []
    for line in lines:
        if line == "":
            if data:
                yield event, json.loads("".join(data))
            event, data = "message", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())
    if data:
        yield event, json.loads("".join(data))


def run_one(client, question: str, headers: dict, path: str = "/chat/stream") -> dict:
    t0 = time.perf_counter()
    out: dict = {"q": question, "ok": False, "ttft_s": None}
    try:
        with client.stream("POST", path, json={"message": question}, headers=headers, timeout=180) as r:
            if r.status_code != 200:
                out["error"] = f"HTTP {r.status_code}"
                return out
            for ev, data in parse_sse(r.iter_lines()):
                if ev == "token" and out["ttft_s"] is None:
                    out["ttft_s"] = time.perf_counter() - t0         # chữ đầu tiên đến máy khách
                if ev == "done":
                    u = data.get("usage") or {}
                    out.update(ok=True, route=data.get("route"), server_ttft_s=(data.get("ttft_ms") or 0) / 1000,
                               input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0),
                               cost_usd=u.get("cost_usd"), llm_calls=u.get("llm_calls"))
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"[:120]
    out["total_s"] = time.perf_counter() - t0
    return out


def percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def summarize(results: list[dict], wall_s: float) -> dict:
    ok = [r for r in results if r["ok"]]
    f = lambda key: [r[key] for r in ok if r.get(key) is not None]  # noqa: E731
    costs = f("cost_usd")
    return {"n": len(results), "ok": len(ok), "errors": len(results) - len(ok), "wall_s": round(wall_s, 2),
            "throughput_rps": round(len(ok) / wall_s, 3) if wall_s > 0 else None,
            "ttft_p50_s": percentile(f("ttft_s"), 50), "ttft_p95_s": percentile(f("ttft_s"), 95),
            "total_p50_s": percentile(f("total_s"), 50), "total_p95_s": percentile(f("total_s"), 95),
            "avg_output_tokens": round(statistics.mean(f("output_tokens")), 1) if f("output_tokens") else None,
            "avg_cost_usd": round(statistics.mean(costs), 6) if costs else None,
            "cost_per_1000_usd": round(statistics.mean(costs) * 1000, 3) if costs else None,
            "routes": {k: sum(1 for r in ok if r.get("route") == k) for k in sorted({r.get("route") for r in ok if r.get("route")})}}


def load_questions(path: str | None, n: int) -> list[str]:
    qs = []
    if path:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from agentic_rag.evaluation import load_jsonl
        qs = [r["q"] for r in load_jsonl(path) if r.get("q")]
    qs = qs or ["Hạn nộp đơn bảo lưu là khi nào?", "Học phí một tín chỉ ngành Công nghệ thông tin là bao nhiêu?", "Xin chào"]
    return [qs[i % len(qs)] for i in range(n)]


def fmt(v):
    return "  n/a" if v is None else f"{v:6.2f}"


def main(argv=None) -> int:
    import httpx
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--n", type=int, default=12, help="Số request mỗi mức song song")
    ap.add_argument("--concurrency", type=int, nargs="+", default=[1, 3])
    ap.add_argument("--file", default=None, help="jsonl có trường q (vd data/eval/rag_eval.jsonl)")
    ap.add_argument("--token-env", default="CAMPUSOPS_BEARER_TOKEN", help="Tên biến môi trường chứa JWT (không truyền token qua argv)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    token = os.getenv(a.token_env)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    report = []
    with httpx.Client(base_url=a.url) as client:
        for c in a.concurrency:
            qs = load_questions(a.file, a.n)
            t0 = time.perf_counter()
            with ThreadPoolExecutor(max_workers=c) as ex:
                results = list(ex.map(lambda q: run_one(client, q, headers), qs))
            s = {"concurrency": c, **summarize(results, time.perf_counter() - t0)}
            report.append(s)
            print(f"c={c:<2} ok={s['ok']}/{s['n']} rps={fmt(s['throughput_rps'])} TTFT p50/p95={fmt(s['ttft_p50_s'])}/{fmt(s['ttft_p95_s'])}s "
                  f"total p50/p95={fmt(s['total_p50_s'])}/{fmt(s['total_p95_s'])}s cost/1000 câu=${s['cost_per_1000_usd']} routes={s['routes']}")
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
