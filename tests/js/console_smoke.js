const { JSDOM } = require("jsdom");
const assert = require("assert");
const calls = [];
const sse = (evt, data) => `event: ${evt}\ndata: ${JSON.stringify(data)}\n\n`;
function streamResponse(text, status = 200, headers = {}) {
  const bytes = Buffer.from(text, "utf-8"); let pos = 0;
  return { ok: status === 200, status, headers: { get: k => headers[k] ?? null },
    json: async () => ({ error: { message: "Bạn gửi quá nhanh" } }),
    body: { getReader: () => ({ read: async () => { if (pos >= bytes.length) return { done: true }; const chunk = bytes.subarray(pos, pos + 7); pos += 7; return { done: false, value: new Uint8Array(chunk) }; } }) } };
}
let scenario = "rag";
const fakeFetch = async (url, opts = {}) => {
  calls.push({ url, opts, body: opts.body ? JSON.parse(opts.body) : null });
  if (url === "/confirm") return { ok: true, status: 200, json: async () => ({ status: "executed", result: "Đã ghi nhận đơn bảo lưu" }) };
  if (scenario === "429") return streamResponse("", 429, { "Retry-After": "3" });
  if (scenario === "401") return streamResponse("", 401);
  const done = { rag: { answer: "Sinh viên phải nộp đơn trước ít nhất 2 tuần [S1].", route: "rag", sources: [{ id: "S1", source: "quy-che.md", section: "Điều 12", score: 0.8 }], warnings: [], ttft_ms: 2100, total_time_ms: 2600, tokens_per_second: 40, session_id: "sess-abcdef123456", trace_id: "abc123abc123", langfuse_trace_id: "f".repeat(32), usage: { llm_calls: 2, tool_calls: 0, input_tokens: 700, output_tokens: 90, cost_usd: 0.000312, usage_estimated: true } },
    cache: { answer: "Trả lời từ cache.", route: "cache", sources: [], warnings: ["cache_hit"], ttft_ms: 12, total_time_ms: 15, session_id: "sess-abcdef123456", usage: { llm_calls: 0, tool_calls: 0, input_tokens: 0, output_tokens: 0, cost_usd: 0 } },
    pending: { answer: "Mình đã tạo yêu cầu, bạn bấm Xác nhận nhé.", route: "agent", sources: [], warnings: [], ttft_ms: 900, total_time_ms: 1200, session_id: "sess-abcdef123456", usage: { llm_calls: 3, tool_calls: 1, input_tokens: 10, output_tokens: 5, cost_usd: 0.0001 }, pending_actions: [{ action_id: "ab12cd34", tool: "submit_leave_request", args: { semester: "HK2 2026-2027", reason: "ốm" }, expires_in_s: 600 }] } }[scenario];
  let body = sse("status", { stage: "routing", message: "Đang định tuyến câu hỏi..." }) + sse("status", { stage: "routed", route: done.route, reason: "tra cứu" })
    + sse("status", { stage: "retrieved", passages_found: 4, best_score: 0.8036 });
  for (const w of done.answer.split(/(\s+)/)) if (w) body += sse("token", { chunk: w });
  return streamResponse(body + sse("done", done));
};
const copied = [];
const sleep = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  const dom = await JSDOM.fromFile(require("path").join(__dirname, "..", "..", "frontend", "index.html"), { runScripts: "dangerously", url: "http://localhost:8000/", pretendToBeVisual: true,
    beforeParse(w) { w.fetch = fakeFetch; w.TextDecoder = TextDecoder; Object.defineProperty(w.navigator, "clipboard", { value: { writeText: t => copied.push(t) }, configurable: true }); } });
  const w = dom.window, d = w.document, $ = s => d.querySelector(s);
  const waitIdle = async () => { for (let i = 0; i < 200 && $("#send").disabled; i++) await sleep(10); await sleep(20); };
  $("#token").value = "test.jwt.token";
  assert.strictEqual(d.querySelectorAll("#chips button").length, 7, "7 nút câu hỏi mẫu");

  // 1) câu hỏi rag qua nút mẫu
  d.querySelector("#chips button").click(); await waitIdle();
  assert.strictEqual(calls[0].url, "/chat/stream"); assert.strictEqual(calls[0].opts.headers.Authorization, "Bearer test.jwt.token"); assert.ok(!calls[0].opts.headers["X-User-Id"] && !calls[0].opts.headers["X-Api-Key"]); assert.strictEqual(calls[0].body.session_id, null);
  const a1 = d.querySelectorAll(".msg.assistant"); const last = a1[a1.length - 1];
  assert.ok(last.querySelector(".bubble").textContent.startsWith("Sinh viên phải nộp đơn"), "hiện câu trả lời");
  assert.ok(last.querySelector("sup.cite") && last.querySelector("sup.cite").title.includes("quy-che.md"), "chú thích [S1] có tooltip nguồn");
  const txt = last.textContent; for (const k of ["route: rag", "chữ đầu: 2.1s", "tổng: 2.6s", "2 lời gọi LLM", "token 700→90 (ước lượng)", "$0.0003", "Route: rag", "Tìm được 4 đoạn", "Hoàn tất"]) assert.ok(txt.includes(k), "thiếu: " + k);
  assert.strictEqual($("#sess").textContent, "phiên sess-abc");
  assert.strictEqual(d.querySelectorAll("#runs tbody tr").length, 1);
  assert.ok($("#totals").textContent.includes("Tổng lời gọi LLM: 2"));
  assert.ok(!$("#send").disabled, "nút gửi được mở lại");
  const btn = t => [...last.querySelectorAll("button.badge")].find(b => b.textContent === t);
  btn("trace_id: abc123abc123").click(); btn("id Langfuse").click();
  assert.deepStrictEqual(copied, ["abc123abc123", "f".repeat(32)], "nút sao chép đúng id: 12 ký tự cho CLI, 32 ký tự cho Langfuse");

  // 2) lượt sau dùng lại session; có link Langfuse khi đã nhập địa chỉ project
  $("#lfbase").value = "https://cloud.langfuse.com/project/abc/traces"; $("#lfbase").dispatchEvent(new w.Event("input"));
  $("#msg").value = "Câu tiếp theo"; $("#send").click(); await waitIdle();
  assert.strictEqual(calls[1].body.session_id, "sess-abcdef123456");
  const link = [...d.querySelectorAll("a.badge")].pop(); assert.strictEqual(link.href, "https://cloud.langfuse.com/project/abc/traces/" + "f".repeat(32));

  // 3) cache
  scenario = "cache"; $("#msg").value = "lặp lại"; $("#send").click(); await waitIdle();
  assert.ok(d.body.textContent.includes("từ cache • 0 lời gọi LLM")); assert.ok($("#totals").textContent.includes("Trúng cache: 1"));

  // 4) xác nhận hành động
  scenario = "pending"; $("#msg").value = "xin bảo lưu"; $("#send").click(); await waitIdle();
  const box = d.querySelector(".pending"); assert.ok(box && box.textContent.includes("submit_leave_request") && box.textContent.includes("HK2 2026-2027"));
  [...box.querySelectorAll("button")].find(b => b.textContent === "Xác nhận").click(); await sleep(50);
  const c = calls[calls.length - 1]; assert.strictEqual(c.url, "/confirm"); assert.deepStrictEqual(c.body, { action_id: "ab12cd34", approve: true }); assert.strictEqual(c.opts.headers.Authorization, "Bearer test.jwt.token");
  assert.ok(box.textContent.includes("✅ Đã thực hiện: Đã ghi nhận đơn bảo lưu"));

  // 5) bị giới hạn tốc độ
  scenario = "429"; $("#msg").value = "nhanh quá"; $("#send").click(); await waitIdle();
  const errs = d.querySelectorAll(".bubble.err"); assert.ok(errs[errs.length - 1].textContent.includes("Thử lại sau 3 giây"));

  // 6) thông báo xác thực nói rõ Bearer token
  scenario = "401"; $("#msg").value = "token lỗi"; $("#send").click(); await waitIdle();
  const authErrs = d.querySelectorAll(".bubble.err");
  assert.ok(authErrs[authErrs.length - 1].textContent.includes("Bearer token"));
  assert.ok(!authErrs[authErrs.length - 1].textContent.includes("API key"));

  // 7) phiên mới
  $("#newSess").click(); assert.strictEqual($("#sess").textContent, "phiên mới");
  console.log("CONSOLE SMOKE TEST: OK (", calls.length, "lời gọi fetch )"); process.exit(0);
})().catch(e => { console.error("FAIL:", e.message); process.exit(1); });
