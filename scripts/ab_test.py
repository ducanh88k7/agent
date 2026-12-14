"""So sánh hai cấu hình trên cùng bộ câu hỏi: chạy `eval-rag` hai lần (mỗi lần một bộ biến môi trường), in bảng số lời gọi / thời gian / chi phí /
chất lượng, và tạo báo cáo HTML so sánh trước/sau.

Ví dụ:
  python scripts/ab_test.py --tags plan --a STEP_MODE=react --b STEP_MODE=auto
  python scripts/ab_test.py --tags plan --limit 6 --a CRITIC_MODE=auto --b CRITIC_MODE=off
Giá trị trong --a/--b GHI ĐÈ file .env cho riêng lần chạy đó. Luôn ép tắt cache, chấm điểm nền và model dự phòng để phép so sánh công bằng.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXED = {"CACHE_MODE": "off", "ONLINE_EVAL_RATE": "0", "LLM_FALLBACK_MODEL": "", "PYTHONUTF8": "1"}


def parse_overrides(items: list[str]) -> dict[str, str]:
    out = {}
    for it in items:
        k, sep, v = it.partition("=")
        if not sep or not k.strip():
            raise ValueError(f"Cần dạng TEN=gia_tri, nhận được: {it!r}")
        out[k.strip()] = v.strip()
    return out


def extract_report_path(stdout: str) -> Path:
    m = re.search(r"Đã lưu báo cáo:\s*(.+)", stdout)
    if not m:
        raise RuntimeError("Không thấy dòng 'Đã lưu báo cáo' trong kết quả eval-rag; xem log bên trên để biết lỗi.")
    return Path(m.group(1).strip())


def run_eval(overrides: dict[str, str], extra_args: list[str], label: str) -> dict:
    env = {**os.environ, **FIXED, **overrides}
    cmd = [sys.executable, "-m", "agentic_rag.cli", "eval-rag", *extra_args]
    print(f"\n=== {label}: {overrides or '(giữ nguyên .env)'}\n$ {' '.join(cmd)}", flush=True)
    p = subprocess.run(cmd, env=env, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    print(p.stdout[-1500:])
    if p.returncode != 0:
        raise RuntimeError(f"eval-rag lỗi (mã {p.returncode}):\n{p.stderr[-800:]}")
    path = extract_report_path(p.stdout)
    path = path if path.is_absolute() else ROOT / path
    return json.loads(path.read_text(encoding="utf-8"))


def _mean(rows: list[dict], key: str):
    vs = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
    return statistics.mean(vs) if vs else None


def summarize_run(result: dict) -> dict:
    rows = [r for r in result["rows"] if not r.get("error")]
    secs = sorted(r["seconds"] for r in rows if isinstance(r.get("seconds"), (int, float)))
    return {"n": len(rows), "errors": result.get("n_errors", 0), "llm_calls": _mean(rows, "llm_calls"), "tool_calls": _mean(rows, "tool_calls"),
            "seconds": _mean(rows, "seconds"), "p95_seconds": secs[min(len(secs) - 1, int(len(secs) * 0.95))] if secs else None,
            "cost_usd": _mean(rows, "cost_usd"), **{m: result["metrics"].get(m) for m in
                                                      ("faithfulness", "answer_correctness", "context_recall", "context_precision", "answer_relevancy")}}


def _f(v, nd=2):
    return "n/a" if v is None else f"{v:.{nd}f}"


def compare(a: dict, b: dict, label_a: str, label_b: str) -> str:
    from agentic_rag.eval_report import build_payload
    sa, sb = summarize_run(a), summarize_run(b)
    sig = build_payload(b, a)["metrics"]
    rows = [("Số câu chấm được", "n", 0), ("Lời gọi LLM / câu", "llm_calls", 1), ("Lần gọi tool / câu", "tool_calls", 1), ("Thời gian TB (giây)", "seconds", 1),
            ("Thời gian p95 (giây)", "p95_seconds", 1), ("Chi phí TB ($)", "cost_usd", 5)]
    q = [("Faithfulness", "faithfulness"), ("Answer Correctness", "answer_correctness"), ("Context Recall", "context_recall"),
         ("Context Precision", "context_precision"), ("Answer Relevancy", "answer_relevancy")]
    out = [f"{'':<24}{label_a:>16}{label_b:>16}{'thay đổi':>14}", "-" * 70]
    for name, key, nd in rows:
        va, vb = sa[key], sb[key]
        ch = "" if va in (None, 0) or vb is None else f"{(vb - va) / va * 100:+.0f}%"
        out.append(f"{name:<24}{_f(va, nd):>16}{_f(vb, nd):>16}{ch:>14}")
    out.append("-" * 70)
    for name, key in q:
        m = sig.get(key, {})
        delta = m.get("delta")
        flag = "" if delta is None else ("  (vượt nhiễu)" if m.get("significant") else "  (có thể chỉ là nhiễu)")
        delta_txt = "" if delta is None else f"{delta:+.2f}"
        out.append(f"{name:<24}{_f(sa[key]):>16}{_f(sb[key]):>16}{delta_txt:>14}{flag}")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--a", nargs="*", default=["STEP_MODE=react"], help="Biến môi trường của cấu hình A (mốc), dạng TEN=gia_tri")
    ap.add_argument("--b", nargs="*", default=["STEP_MODE=auto"], help="Biến môi trường của cấu hình B (thử nghiệm)")
    ap.add_argument("--file", default=None)
    ap.add_argument("--tags", default="plan")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--judge-model", default=None)
    ap.add_argument("--open", action="store_true", help="Mở báo cáo HTML so sánh")
    a = ap.parse_args(argv)
    extra = ["--tags", a.tags] + (["--file", a.file] if a.file else []) + (["--limit", str(a.limit)] if a.limit else []) + \
            (["--judge-model", a.judge_model] if a.judge_model else [])
    ov_a, ov_b = parse_overrides(a.a), parse_overrides(a.b)
    res_a = run_eval(ov_a, extra, "A (mốc)")
    res_b = run_eval(ov_b, extra, "B (thử nghiệm)")
    label = lambda o: ",".join(f"{k}={v}" for k, v in o.items()) or ".env"  # noqa: E731
    print("\n" + compare(res_a, res_b, label(ov_a)[:15], label(ov_b)[:15]))
    sys.path.insert(0, str(ROOT / "src"))
    from agentic_rag.eval_report import write_html
    html = write_html(res_b, ROOT / "runs" / "eval" / f"ab_{datetime.now():%Y%m%d_%H%M%S}.html", res_a, open_browser=a.open)
    print("\nBáo cáo HTML so sánh:", html)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
