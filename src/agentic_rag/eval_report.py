"""Báo cáo HTML trực quan cho kết quả `eval-rag`: thẻ chỉ số, thanh màu, bảng từng câu (bấm để xem chi tiết), so sánh trước/sau.

Dùng:
    python -m agentic_rag.eval_report runs/eval/rag_eval_XXXX.json --open
    python -m agentic_rag.eval_report runs/eval/moi.json --baseline runs/eval/cu.json --open     # so sánh hai lần chạy
hoặc thêm cờ --html (và --open, --baseline) vào lệnh `eval-rag`.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import webbrowser
from pathlib import Path

from .rag_eval import METRICS


def _stats(rows: list[dict], key: str) -> dict:
    vals = [r[key] for r in rows if not r.get("error") and isinstance(r.get(key), (int, float))]
    n = len(vals)
    mean = statistics.mean(vals) if vals else None
    se = statistics.stdev(vals) / math.sqrt(n) if n > 1 else None      # sai số chuẩn của trung bình
    return {"mean": mean, "se": se, "n": n}


def build_payload(result: dict, baseline: dict | None = None) -> dict:
    rows = result.get("rows", [])
    metrics = {m: _stats(rows, m) for m in METRICS}
    refusals = [r["refusal_ok"] for r in rows if not r.get("error") and r.get("refusal_ok") is not None]
    metrics["refusal_accuracy"] = {"mean": sum(refusals) / len(refusals) if refusals else None, "se": None, "n": len(refusals)}
    payload = {"title": Path(result.get("dataset", "")).name or "eval-rag", "judge_model": result.get("judge_model"),
               "judge_calls": result.get("judge_calls"), "n": result.get("n"), "n_errors": result.get("n_errors"),
               "metrics": metrics, "by_route": result.get("by_route", {}), "rows": rows, "baseline": None}
    if baseline:
        bm = {m: _stats(baseline.get("rows", []), m) for m in METRICS}
        payload["baseline"] = {"n": baseline.get("n"), "judge_model": baseline.get("judge_model"), "metrics": bm,
                               "by_q": {r["q"]: {m: r.get(m) for m in METRICS} for r in baseline.get("rows", [])}}
        for m in METRICS:                                   # chênh lệch có vượt nhiễu không? (xấp xỉ 2 sai số chuẩn)
            a, b = metrics[m], bm[m]
            if a["mean"] is not None and b["mean"] is not None:
                delta = a["mean"] - b["mean"]
                noise = math.sqrt((a["se"] or 0) ** 2 + (b["se"] or 0) ** 2)
                payload["metrics"][m]["delta"] = delta
                payload["metrics"][m]["significant"] = bool(noise and abs(delta) > 2 * noise)
    return payload


def render_html(result: dict, baseline: dict | None = None) -> str:
    data = json.dumps(build_payload(result, baseline), ensure_ascii=False).replace("</", "<\\/")
    return _TEMPLATE.replace("__DATA__", data)


def write_html(result: dict, out: str | Path, baseline: dict | None = None, open_browser: bool = False) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(result, baseline), encoding="utf-8")
    if open_browser:
        webbrowser.open(out.resolve().as_uri())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Tạo báo cáo HTML từ file JSON của eval-rag")
    ap.add_argument("report")
    ap.add_argument("--baseline", default=None, help="Báo cáo cũ để so sánh trước/sau")
    ap.add_argument("--out", default=None)
    ap.add_argument("--open", action="store_true", help="Mở bằng trình duyệt")
    a = ap.parse_args(argv)
    result = json.loads(Path(a.report).read_text(encoding="utf-8"))
    baseline = json.loads(Path(a.baseline).read_text(encoding="utf-8")) if a.baseline else None
    out = write_html(result, a.out or Path(a.report).with_suffix(".html"), baseline, a.open)
    print("Đã tạo:", out)
    return 0


_TEMPLATE = r"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>Báo cáo đánh giá RAG</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#f6f7f9;--card:#fff;--fg:#1c2330;--muted:#667085;--line:#e4e7ec;--good:#12b76a;--mid:#f79009;--bad:#f04438;--accent:#2563eb}
@media (prefers-color-scheme:dark){:root{--bg:#10141b;--card:#171c26;--fg:#e6e9ef;--muted:#98a2b3;--line:#2a3140;--accent:#6ea0ff}}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 system-ui,Segoe UI,Arial,sans-serif;background:var(--bg);color:var(--fg)}
header{padding:20px 28px 8px}h1{margin:0 0 4px;font-size:20px}.sub{color:var(--muted)}
main{padding:8px 28px 40px;max-width:1280px;margin:auto}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:12px;margin:12px 0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.card .name{color:var(--muted);font-size:12px}.card .val{font-size:26px;font-weight:650}.card .se{color:var(--muted);font-size:12px}
.bar{height:6px;background:var(--line);border-radius:4px;margin:6px 0;overflow:hidden}.bar>i{display:block;height:100%}
.delta{font-size:12px;font-weight:600}.delta.up{color:var(--good)}.delta.down{color:var(--bad)}.delta small{font-weight:400;color:var(--muted)}
.tools{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin:8px 0}select,input[type=text]{background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:5px 8px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{cursor:pointer;font-size:12px;color:var(--muted);user-select:none;white-space:nowrap}
td.num{text-align:center;font-variant-numeric:tabular-nums;font-weight:600}tr.row{cursor:pointer}tr.row:hover{background:color-mix(in srgb,var(--accent) 6%,transparent)}
.s-good{background:color-mix(in srgb,var(--good) 22%,transparent)}.s-mid{background:color-mix(in srgb,var(--mid) 24%,transparent)}.s-bad{background:color-mix(in srgb,var(--bad) 26%,transparent)}
.badge{display:inline-block;padding:1px 8px;border-radius:99px;font-size:12px;background:var(--line)}
.detail td{background:color-mix(in srgb,var(--accent) 4%,var(--card))}.detail h4{margin:10px 0 4px;font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.detail pre{white-space:pre-wrap;margin:0;font:inherit}.ctx{border-left:3px solid var(--line);padding:2px 10px;margin:4px 0}
.note{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--accent);padding:10px 14px;border-radius:8px;margin:10px 0;color:var(--muted)}
.hint{color:var(--muted);font-size:12px}
</style></head><body>
<header><h1>Báo cáo đánh giá RAG</h1><div class="sub" id="sub"></div></header>
<main>
<div class="cards" id="cards"></div>
<div class="note" id="note"></div>
<h3>Theo route</h3><div id="routes"></div>
<h3>Từng câu hỏi <span class="hint">(bấm tiêu đề cột để sắp xếp, bấm một dòng để xem chi tiết)</span></h3>
<div class="tools"><label>Route <select id="fRoute"></select></label><label>Tag <select id="fTag"></select></label>
<label><input type="checkbox" id="fLow"> chỉ câu có điểm thấp (&lt; 0,6)</label><input type="text" id="fText" placeholder="lọc theo nội dung câu hỏi"></div>
<div style="overflow-x:auto"><table id="tbl"><thead></thead><tbody></tbody></table></div>
</main>
<script>
const D = __DATA__;
const NAMES = {context_precision:'Context Precision',context_recall:'Context Recall',faithfulness:'Faithfulness',answer_relevancy:'Answer Relevancy',answer_correctness:'Answer Correctness',refusal_accuracy:'Refusal accuracy'};
const SHORT = {context_precision:'CP',context_recall:'CR',faithfulness:'F',answer_relevancy:'AR',answer_correctness:'AC'};
const HELP = {context_precision:'Đoạn tìm về có hữu ích và xếp trên đầu không',context_recall:'Tài liệu tìm về có đủ ý của đáp án chuẩn không',faithfulness:'Câu trả lời có bị bịa ngoài tài liệu không',answer_relevancy:'Có đúng trọng tâm câu hỏi không',answer_correctness:'Có khớp đáp án chuẩn không',refusal_accuracy:'Câu không có trong tài liệu: có từ chối đúng không'};
const $ = s => document.querySelector(s);
const el = (t, c, x) => { const e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; };
const f2 = v => v == null ? '–' : v.toFixed(2);
const cls = v => v == null ? '' : v >= 0.75 ? 's-good' : v >= 0.5 ? 's-mid' : 's-bad';
const col = v => v == null ? 'var(--line)' : v >= 0.75 ? 'var(--good)' : v >= 0.5 ? 'var(--mid)' : 'var(--bad)';

$('#sub').textContent = `${D.title} · ${D.n} câu (lỗi: ${D.n_errors}) · giám khảo: ${D.judge_model} (${D.judge_calls} lời gọi)` + (D.baseline ? ` · so với bản trước (n=${D.baseline.n})` : '');

// ----- thẻ chỉ số
for (const [k, name] of Object.entries(NAMES)) {
  const m = D.metrics[k] || {}; const c = el('div', 'card'); c.title = HELP[k];
  c.append(el('div', 'name', name), el('div', 'val', f2(m.mean)));
  const bar = el('div', 'bar'), fill = el('i'); fill.style.width = ((m.mean || 0) * 100) + '%'; fill.style.background = col(m.mean); bar.append(fill); c.append(bar);
  c.append(el('div', 'se', m.se != null ? `± ${m.se.toFixed(2)} (n=${m.n})` : `n=${m.n || 0}`));
  if (m.delta != null) {
    const d = el('div', 'delta ' + (m.delta >= 0 ? 'up' : 'down'), `${m.delta >= 0 ? '▲' : '▼'} ${Math.abs(m.delta).toFixed(2)} `);
    d.append(el('small', '', m.significant ? 'vượt nhiễu' : 'có thể chỉ là nhiễu')); c.append(d);
  }
  $('#cards').append(c);
}
$('#note').textContent = 'Mẹo đọc: "±" là sai số chuẩn của trung bình. Với ít câu hỏi, chênh lệch nhỏ hơn khoảng 2 lần sai số chưa chắc là cải thiện thật. ' +
  'Context Recall thấp = tìm thiếu tài liệu (sửa tầng tìm kiếm). Recall cao nhưng Faithfulness thấp = mô hình bịa dù có tài liệu (sửa prompt/kiểm tra trích dẫn).';

// ----- theo route
const rt = el('table'); rt.innerHTML = '<thead><tr><th>Route</th><th>Số câu</th><th>Faithfulness</th><th>Correctness</th></tr></thead>';
const rb = el('tbody'); for (const [r, v] of Object.entries(D.by_route)) { const tr = el('tr'); tr.append(el('td', '', r), el('td', '', v.n)); for (const k of ['faithfulness', 'answer_correctness']) tr.append(el('td', 'num ' + cls(v[k]), f2(v[k]))); rb.append(tr); }
rt.append(rb); $('#routes').append(rt);

// ----- bảng từng câu
let sortKey = null, sortDir = -1; const open = new Set();
const routes = ['(tất cả)', ...new Set(D.rows.map(r => r.route).filter(Boolean))];
const tags = ['(tất cả)', ...new Set(D.rows.flatMap(r => r.tags || []))];
for (const [id, list] of [['#fRoute', routes], ['#fTag', tags]]) for (const x of list) $(id).append(new Option(x, x));
const cols = [['#', null], ['Câu hỏi', 'q'], ['Route', 'route'], ...Object.keys(SHORT).map(k => [SHORT[k], k]), ['Từ chối đúng', 'refusal_ok'], ['Giây', 'seconds'], ['Lời gọi', 'llm_calls']];
const thead = $('#tbl thead'); const htr = el('tr');
for (const [label, key] of cols) { const th = el('th', '', label); if (key) th.onclick = () => { sortDir = sortKey === key ? -sortDir : -1; sortKey = key; draw(); }; if (SHORT && Object.values(SHORT).includes(label)) th.title = HELP[key]; htr.append(th); }
thead.append(htr);
const low = r => Object.keys(SHORT).some(k => typeof r[k] === 'number' && r[k] < 0.6) || r.error || r.refusal_ok === false;
function draw() {
  const rf = $('#fRoute').value, tg = $('#fTag').value, onlyLow = $('#fLow').checked, tx = $('#fText').value.toLowerCase();
  let rows = D.rows.map((r, i) => ({ ...r, _i: i + 1 })).filter(r => (rf === '(tất cả)' || r.route === rf) && (tg === '(tất cả)' || (r.tags || []).includes(tg)) && (!onlyLow || low(r)) && (!tx || r.q.toLowerCase().includes(tx)));
  if (sortKey) rows.sort((a, b) => ((a[sortKey] ?? -1) > (b[sortKey] ?? -1) ? 1 : -1) * sortDir);
  const tb = $('#tbl tbody'); tb.replaceChildren();
  for (const r of rows) {
    const tr = el('tr', 'row'); tr.append(el('td', '', r._i), el('td', '', r.q));
    const rb = el('td'); rb.append(el('span', 'badge', r.error ? 'lỗi' : (r.route || '–'))); tr.append(rb);
    for (const k of Object.keys(SHORT)) { const v = r[k]; const base = D.baseline && D.baseline.by_q[r.q] ? D.baseline.by_q[r.q][k] : null; const td = el('td', 'num ' + cls(v), f2(v)); if (typeof v === 'number' && typeof base === 'number' && Math.abs(v - base) >= 0.01) td.title = `trước: ${f2(base)}`; tr.append(td); }
    tr.append(el('td', 'num ' + (r.refusal_ok === true ? 's-good' : r.refusal_ok === false ? 's-bad' : ''), r.refusal_ok == null ? '–' : (r.refusal_ok ? '✓' : '✗')), el('td', 'num', r.seconds ?? '–'), el('td', 'num', r.llm_calls ?? '–'));
    tr.onclick = () => { open.has(r._i) ? open.delete(r._i) : open.add(r._i); draw(); };
    tb.append(tr);
    if (open.has(r._i)) {
      const dt = el('tr', 'detail'), td = el('td'); td.colSpan = cols.length;
      const sec = (title, text) => { td.append(el('h4', '', title)); const p = el('pre'); p.textContent = text || '(trống)'; td.append(p); };
      sec('Đáp án chuẩn', r.ground_truth); sec('Câu trả lời của hệ thống', r.answer || r.error);
      td.append(el('h4', '', `Đoạn tài liệu tìm về (${(r.contexts || []).length})`)); for (const c of (r.contexts || [])) td.append(el('div', 'ctx', c));
      if ((r.warnings || []).length) sec('Cảnh báo', r.warnings.join(', ')); if (r.trace_id) sec('Trace id', r.trace_id);
      dt.append(td); tb.append(dt);
    }
  }
}
for (const id of ['#fRoute', '#fTag', '#fLow']) $(id).onchange = draw; $('#fText').oninput = draw; draw();
</script></body></html>
"""

if __name__ == "__main__":
    raise SystemExit(main())
