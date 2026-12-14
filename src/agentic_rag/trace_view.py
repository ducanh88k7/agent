"""Đọc một trace đã lưu (runs/<trace_id>.jsonl) thành bản "luồng chạy" dễ hiểu: mỗi lời gọi LLM làm việc gì, tool nào, mất bao lâu.

Dùng:
    python -m agentic_rag.cli trace <trace_id>          # bản dễ đọc (thêm --raw để xem từng dòng JSON như cũ)
    python -m agentic_rag.trace_view runs/<trace_id>.jsonl [--out luong.txt]
trace_id nằm trong metadata của span gốc `agentic_rag` trên Langfuse (trường trace_id), hoặc ở huy hiệu "trace ..." trên giao diện chat.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

# Nhận diện vai trò của một lời gọi LLM qua nhãn: ReAct có nhãn "<agent>#<bước>", còn lại nhãn là 48 ký tự đầu của system prompt.
_HEADS = [
    ("ROUTER", "router", "Router: phân loại câu hỏi"),
    ("PLANNER revising", "replan", "Lập lại kế hoạch (bước lỗi/thiếu)"),
    ("PLANNER", "planner", "Planner: chia thành các bước"),
    ("FINAL answer from the results", "synth", "Tổng hợp câu trả lời cuối"),
    ("strict REVIEWER", "critic", "Critic: chấm câu trả lời"),
    ("REVISE a draft", "revise", "Viết lại theo góp ý critic"),
    ("history-summary", "summary", "Nén lịch sử hội thoại"),
    ("You answer questions for", "rag_answer", "Viết câu trả lời từ tài liệu"),
    ("friendly assistant", "direct", "Trả lời trực tiếp"),
]
_REACT = re.compile(r"^(agent|step:[^#]+)#(\d+|final)$")


_HEX32 = re.compile(r"^[0-9a-f]{32}$")


def langfuse_id_for(trace_id: str) -> str:
    """Id trace trên Langfuse (32 ký tự) suy ra từ trace_id 12 ký tự của mình: sha256(seed)[:16] dạng hex — trùng với Langfuse.create_trace_id(seed=...)."""
    return hashlib.sha256(trace_id.encode("utf-8")).digest()[:16].hex()


def resolve_trace_file(trace_dir: str | Path, trace_id: str) -> Path:
    """Nhận trace_id 12 ký tự (tên file) HOẶC id 32 ký tự của Langfuse (tìm file có id sinh ra trùng khớp)."""
    d, tid = Path(trace_dir), trace_id.strip()
    direct = d / f"{tid.removesuffix('.jsonl')}.jsonl"
    if direct.exists():
        return direct
    if _HEX32.match(tid.lower()):
        for p in d.glob("*.jsonl"):
            if langfuse_id_for(p.stem) == tid.lower():
                return p
    recent = sorted(d.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:5] if d.exists() else []
    hint = "\n".join(f"  {p.stem}" for p in recent) or "  (thư mục chưa có trace nào)"
    raise FileNotFoundError(f"Không tìm thấy trace '{tid}' trong '{d}'.\n"
                            f"Cần trace_id 12 ký tự (tên file trong thư mục đó) hoặc id 32 ký tự của Langfuse.\n5 trace gần nhất:\n{hint}")


def load_events(path: str | Path) -> list[dict]:
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def classify(ev: dict) -> tuple[str, str]:
    """(nhóm, mô tả) của một sự kiện llm_call / llm."""
    if ev.get("kind") == "llm":                                   # trace cũ, trước khi có span llm_call
        return f"{ev.get('agent', 'agent')}", f"ReAct {ev.get('agent')} bước {ev.get('step')}"
    label = ev.get("label") or ""
    m = _REACT.match(label)
    if m:
        who, n = m.groups()
        what = "chốt câu trả lời (hết số bước)" if n == "final" else f"vòng ReAct #{n}"
        return who, f"{'Agent' if who == 'agent' else 'Bước ' + who[5:]}: {what}"
    for head, role, desc in _HEADS:
        if head in label:
            return role, desc
    return "khac", f"Lời gọi khác ({label[:40] or 'không có nhãn'})"


def _short(x, n=80) -> str:
    s = x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)
    s = re.sub(r"\s+", " ", s)
    return s if len(s) <= n else s[: n - 1] + "…"


def analyze(events: list[dict]) -> dict:
    rows, current = [], None
    roles = Counter()
    role_stats: dict[str, dict] = defaultdict(lambda: {"calls": 0, "tin": 0, "tout": 0, "ms": 0, "cost": 0.0})
    tools = defaultdict(lambda: {"n": 0, "ms": 0, "fail": 0})
    per_group_tools: Counter = Counter()
    repeats: Counter = Counter()
    prev_t = 0.0
    for ev in events:
        kind, t = ev.get("kind"), float(ev.get("t", 0) or 0)
        row = {"t": t, "dt": round(t - prev_t, 2), "kind": kind, "group": current}
        prev_t = t
        if kind in ("llm_call", "llm"):
            group, desc = classify(ev)
            current = group
            row.update(group=group, title=desc)
            def _num(v, cast=int, default=0):
                try:
                    return cast(v)
                except Exception:
                    return default

            ms = _num(ev.get("ms") or 0)
            tin, tout = _num(ev.get("tokens_in") or 0), _num(ev.get("tokens_out") or 0)
            roles[group] += 1
            st = role_stats[group]
            st["calls"] += 1; st["tin"] += tin; st["tout"] += tout; st["ms"] += ms; st["cost"] += _num(ev.get("cost_usd") or 0.0, float, 0.0)
            bits = [f"{ev.get('model', '?')}", f"{ms}ms", f"vào {tin} / ra {tout} token"]
            if ev.get("json"):
                bits.append("JSON")
            if ev.get("stream"):
                bits.append(f"stream, chữ đầu sau {ev.get('ttft_ms')}ms")
            if ev.get("tool_calls"):
                bits.append("→ xin gọi tool: " + ", ".join(ev["tool_calls"]))
            if ev.get("retries"):
                bits.append(f"đã retry {ev['retries']} lần")
            if ev.get("fallback_model"):
                bits.append(f"dùng model dự phòng {ev['fallback_model']}")
            if ev.get("error"):
                bits.append("LỖI: " + _short(ev["error"], 60))
            row["detail"] = " • ".join(bits)
        elif kind == "tool":
            name = ev.get("name", "?")
            ms = int(ev.get("ms") or 0)
            tools[name]["n"] += 1; tools[name]["ms"] += ms; tools[name]["fail"] += 0 if ev.get("ok", True) else 1
            per_group_tools[current] += 1
            repeats[(current, name, json.dumps(ev.get("args"), sort_keys=True, ensure_ascii=False))] += 1
            row.update(title=f"Tool {name}", detail=f"{'OK' if ev.get('ok', True) else 'LỖI'} • {ms}ms • tham số {_short(ev.get('args'), 70)} → {_short(ev.get('result'), 70)}")
        elif kind == "route":
            row.update(title=f"Route → {ev.get('route')}", detail=_short(ev.get("reason") or ev.get("note") or "", 100))
        elif kind == "plan":
            steps = ev.get("steps") or []
            row.update(title=f"Kế hoạch ({len(steps)} bước)" if steps else "Kế hoạch",
                       detail=" | ".join(f"{s.get('id')}: {_short(s.get('goal'), 45)}" for s in steps) or _short(ev.get("note") or ev.get("replan") or "", 100))
        elif kind == "step":
            row.update(title=f"Bước {ev.get('id')} xong: {ev.get('status')}", detail=f"{ev.get('tool_calls', '?')} tool • " + _short(ev.get("answer") or "", 90))
            current = None
        elif kind == "retrieve":
            row.update(title="Tìm tài liệu", detail=f"tìm được {ev.get('found')} đoạn, điểm tốt nhất {ev.get('best')} • câu: {_short(ev.get('query') or '', 60)}")
        elif kind in ("check", "critic"):
            row.update(title="Kiểm tra" if kind == "check" else "Critic", detail=_short({k: v for k, v in ev.items() if k not in ("t", "kind")}, 110))
        elif kind == "cache":
            row.update(title="Trúng cache", detail=_short({k: v for k, v in ev.items() if k not in ("t", "kind")}, 100))
        else:
            row.update(title=str(kind), detail=_short({k: v for k, v in ev.items() if k not in ("t", "kind")}, 110))
        rows.append(row)
    total_t = events[-1].get("t", 0) if events else 0
    llm_ms = sum(s["ms"] for s in role_stats.values()); tool_ms = sum(s["ms"] for s in tools.values())
    dup = [(g, n, a, c) for (g, n, a), c in repeats.items() if c >= 2]
    return {"rows": rows, "roles": dict(roles), "role_stats": dict(role_stats), "tools": dict(tools), "per_group_tools": dict(per_group_tools),
            "total_s": total_t, "llm_calls": sum(roles.values()), "tool_calls": sum(t["n"] for t in tools.values()),
            "llm_ms": llm_ms, "tool_ms": tool_ms, "duplicates": dup}


def render(events: list[dict], trace_id: str | None = None) -> str:
    a = analyze(events)
    route = next((e.get("route") for e in events if e.get("kind") == "route"), "?")
    ids = f" • trace_id={trace_id} • Langfuse={langfuse_id_for(trace_id)}" if trace_id else ""
    out = [f"LUỒNG CHẠY — route={route} • {a['llm_calls']} lời gọi LLM • {a['tool_calls']} lần gọi tool • {a['total_s']}s{ids}", "=" * 100,
           f"{'#':>3} {'t(s)':>6} {'+dt':>6}  {'việc':<30} chi tiết", "-" * 100]
    for i, r in enumerate(a["rows"], 1):
        out.append(f"{i:>3} {r['t']:>6.1f} {r['dt']:>6.1f}  {r['title'][:30]:<30} {r.get('detail', '')}")
    out += ["", "TỔNG HỢP", "-" * 100]
    parts = []
    for role, n in sorted(a["roles"].items(), key=lambda kv: -kv[1]):
        s = a["role_stats"][role]
        parts.append(f"  {role:<12} {n:>3} lời gọi  {s['ms'] / 1000:>6.1f}s  vào {s['tin']:>6} / ra {s['tout']:>5} token  ${s['cost']:.5f}")
    out += ["Lời lời gọi LLM theo vai trò:".replace("Lời lời", "Lời")] + parts
    out.append(f"  Cộng: {a['llm_calls']} lời gọi, {a['llm_ms'] / 1000:.1f}s gọi LLM" + (f" (~{100 * a['llm_ms'] / 1000 / a['total_s']:.0f}% tổng thời gian)" if a["total_s"] else ""))
    if a["tools"]:
        out += ["", "Tool:"] + [f"  {n:<22} {s['n']:>3} lần  {s['ms']:>6}ms  lỗi {s['fail']}" for n, s in sorted(a["tools"].items(), key=lambda kv: -kv[1]["n"])]
    react_groups = [g for g in a["roles"] if g == "agent" or str(g).startswith("step:")]
    if react_groups:
        out += ["", "Vì sao nhiều lời gọi? Mỗi vòng ReAct = LLM quyết định → (gọi tool) → LLM đọc kết quả; một bước có k lần gọi tool thì cần ≥ k+1 lời gọi:"]
        for g in react_groups:
            out.append(f"  {g:<10} {a['roles'][g]} lời gọi LLM, {a['per_group_tools'].get(g, 0)} lần gọi tool")
        fixed = sum(a["roles"].get(r, 0) for r in ("router", "planner", "replan", "synth", "critic", "revise", "summary", "rag_answer", "direct"))
        out.append(f"  Ngoài ReAct còn {fixed} lời gọi cố định (router, planner, tổng hợp, critic...).")
    if a["duplicates"]:
        out += ["", "Cần xem lại (cùng tool, cùng tham số, gọi lặp):"] + [f"  {g}: {n}({_short(arg, 60)}) × {c}" for g, n, arg, c in a["duplicates"]]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Hiển thị luồng chạy của một trace đã lưu")
    ap.add_argument("path")
    ap.add_argument("--out", default=None, help="Ghi ra file UTF-8 thay vì in ra màn hình")
    a = ap.parse_args(argv)
    text = render(load_events(a.path))
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print("Đã ghi:", a.out)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
