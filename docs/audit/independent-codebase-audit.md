# Independent Codebase Audit — CampusOps AI (`agentic-rag`)

**Ngày kiểm toán:** 2026-12-14  
**Phạm vi:** Phase A — Đánh giá độc lập toàn bộ kiến trúc và mã nguồn hiện tại trong `c:\Users\Admin\PycharmProjects\agentic-rag` (chưa chỉnh sửa mã nguồn).  
**Mục tiêu sản phẩm đối chiếu:** CampusOps AI – Enterprise Knowledge & Workflow Assistant (Vertical đầu tiên: University Operations).

---

## 1. Quy ước phân loại (Theo Section 5)

- **A. EXISTING AND WORKING**: Đã có, hoạt động đúng chức năng thiết kế, có kiểm thử xác nhận (hoặc kiểm tra trực tiếp không phát hiện lỗi chặn).
- **B. EXISTING BUT INCOMPLETE**: Đã có nền tảng hoạt động nhưng thiếu năng lực quan trọng cho môi trường production/enterprise hoặc thiếu phòng vệ ở biên.
- **C. EXISTING BUT DEFECTIVE**: Đã có nhưng tồn tại lỗi logic, lỗi đồng thời (concurrency), lỗ hổng bảo mật/cô lập dữ liệu, hoặc hành vi sai lệch giữa các luồng.
- **D. MISSING**: Chưa tồn tại trong codebase.
- **E. NOT VERIFIED**: Chưa thể xác minh runtime thực tế trong phiên audit (ví dụ: tích hợp PostgreSQL/pgvector thật, Langfuse cloud export trong sandbox offline, LLM provider thật).

---

## 2. Xác minh trạng thái M0 (Foundation Stabilization)

Kiểm tra trực tiếp [tests/test_m0_foundation.py](file:///c:/Users/Admin/PycharmProjects/agentic-rag/tests/test_m0_foundation.py) (chạy thực tế: **12 PASSED in 0.80s**):
- **M0-001 (Legacy `imp` removal)**: **PASSED** — `test_no_legacy_imp_imports_in_source` xác nhận không còn `import imp` trong `src/agentic_rag/`, `llm/base.py` và `retry.py` import sạch trên Python 3.10+.
- **M0-003 (Budget tracking & stream cancellation)**: **PASSED** — `TracedLLM.chat` và `TracedLLM.chat_stream` ghi nhận usage thực hoặc ước lượng khi thiếu usage / stream lỗi / timeout / generator `.close()`.
  - *Gap còn tồn tại sau M0*: `Budget` chỉ kiểm tra sau khi gọi (`post-hoc`), **chưa có pre-call token reservation** và **chưa giới hạn số provider HTTP attempt** qua `retry_call` + `FallbackLLM` (xem mục 3.3).
- **M0-004 (Trace privacy defaults & redaction)**: **PASSED** — Mặc định `TRACE_CONTENT=0`, `TRACE_LLM_IO=0`; dữ liệu nhạy cảm (`sk-...`, email, SĐT, `Bearer ...`, `SV\d{3,}`, `password=...`) được che trước khi ghi JSONL/Langfuse.
  - *Gap còn tồn tại sau M0*: `Tracer.set_identity` dùng salt tĩnh; khi bật `TRACE_CONTENT=1`, tên sinh viên/GPA/kỷ luật chưa được redact; `retry.py` log thô `str(e)[:160]` (xem mục 3.8).

**Tình trạng chạy toàn bộ test suite trong sandbox:**
- `tests/test_m0_foundation.py`: **PASSED** (12/12).
- Toàn bộ `pytest` (`python -m pytest -q`): **BLOCKED / TIMED OUT** trong sandbox không có mạng tại `tests/test_agent_core.py::test_router_falls_back_to_agent_on_garbage` do `config.py` nạp `.env` chứa key Langfuse thật khiến SDK chờ kết nối mạng/export trong môi trường offline.
- `tests/test_pgvector.py`, `tests/test_students_db.py`: **NOT RUN / NOT VERIFIED** (yêu cầu PostgreSQL runtime).

---

## 3. Đánh giá chi tiết theo từng thành phần

### 3.1. Kiến trúc, Cấu hình & Ranh giới Module
- **`config.py` (`Settings`, `from_env`, L41–137)** — **A. EXISTING AND WORKING**
  - Tập trung cấu hình qua biến môi trường, có `load_dotenv()`.
  - *Lưu ý*: Chưa validate chéo các biến bắt buộc khi bật chế độ production (ví dụ cảnh báo nếu `API_KEY` trống khi chạy HTTP server ngoài localhost).
- **`factory.py` (`build_app`, L12–16)** — **A. EXISTING AND WORKING**
  - Lắp ráp sạch `Settings` -> `RAGPipeline` -> `LLMClient` -> `ToolRegistry` -> `AgenticRAG`, hỗ trợ tiêm mock khi test.
- **`students.py` (`StudentRepository`, `JsonStudentRepo`, `PgStudentRepo`, L10–76)** — **B. EXISTING BUT INCOMPLETE**
  - Giao diện `StudentRepository.get(student_id)` tách biệt nguồn JSON và Postgres; `PgStudentRepo` dùng truy vấn tham số hóa `%s` chống SQL injection (L33–38).
  - *Thiếu*: Mở kết nối mới mỗi lần gọi (`psycopg.connect`), chưa có connection pool (`psycopg_pool`), và `JsonStudentRepo.get` đọc lại toàn bộ file JSON mỗi request (L19).

### 3.2. LLM Integration & Resilience (`src/agentic_rag/llm/`, `retry.py`, `pricing.py`)
- **`llm/__init__.py` (`make_llm`, L6–26)** — **A. EXISTING AND WORKING**
- **`llm/mock.py` (`MockLLM`, L27–51)** — **A. EXISTING AND WORKING**
- **`llm/base.py` (`LLMClient`, `Usage`, `_RateLimiter`, L48–201)** — **B. EXISTING BUT INCOMPLETE**
  - `Usage.add()` (L54–63) đặt lại `_charged_budget = False` khi cộng `Usage` đã tính phí với `Usage` chưa tính phí -> nguy cơ tính trùng nếu `Budget.charge_llm` được gọi lại.
  - `_RateLimiter.wait()` (L184–196) nhả `_lock` khi ngủ mà không giữ chỗ (slot reservation), có thể vượt RPM khi nhiều luồng thức dậy cùng lúc.
- **`llm/traced.py` (`TracedLLM`, L56–159)** — **C. EXISTING BUT DEFECTIVE**
  - **P0 — Không có Provider Attempt Budget Enforcement**: `TracedLLM.chat` chỉ kiểm tra `budget.llm_exhausted()` trước khi gọi, không truyền số attempt còn lại vào `retry_call` hay `FallbackLLM`. Khi còn 1 lượt trong `Budget`, 1 lệnh `chat()` vẫn có thể bắn tối đa **8 HTTP request** (`4` primary + `4` fallback).
  - **P0 — Không có Pre-call Token Reservation**: Chỉ kiểm tra `tokens >= max_tokens` từ các lượt trước; khi `parallel_steps=True`, nhiều luồng có thể cùng qua kiểm tra và vượt trần `max_total_tokens`.
  - **Mất thống kê retry/token khi fallback**: `FallbackLLM.chat` gọi `self._inner.chat` 2 lần làm `retry_call` reset `_tls.retries = 0`, bỏ sót số lần thử thất bại ở model chính.
  - **Lỗi ở `chat_stream()` (L131, L148–157)**: Đọc `self._budget.tokens` không qua `_lock`; gán cứng `calls=1` và `label=None`; dùng `model` chính thay vì `last_fallback_model()`.
- **`llm/fallback.py` (`FallbackLLM`, L22–60)** — **C. EXISTING BUT DEFECTIVE**
  - Khuếch đại số lần gọi provider (lên tới 8 lần), ghi đè `_tls.retries`, và `chat_stream()` không ghi nhận `_tls.used = self.fallback_model`.
- **`llm/gemini_client.py` (`GeminiClient`, L27–117)** — **C. EXISTING BUT DEFECTIVE**
  - `_chat()` (L79–80) bọc mọi lỗi SDK vào `LLMError(f"Gemini lỗi: {e}")`, làm mất thuộc tính `status_code`/`code` và đưa thông báo lỗi thô của SDK vào `LLMError`.
  - `_chat_stream()` (L113–117) bắt `except Exception:` rồi fallback sang `self._chat()` non-streaming ngay cả khi đã yield chunk hoặc gặp lỗi 4xx/auth.
  - `_chat()` bỏ qua `json_mode=True` nếu `tools` khác rỗng (L69–75); `_chat_stream()` không truyền `tools` vào config (L99–103).
- **`llm/anthropic_client.py` (`AnthropicClient`, L9–63)** — **B. EXISTING BUT INCOMPLETE**
  - Bỏ qua tham số `json_mode` (L51); không bọc `anthropic.APIError` thành `LLMError` (L59) khiến `orchestrator.py` bắt nhầm thành `internal_error`; chưa hỗ trợ streaming thật.
- **`retry.py` (`is_retryable`, `retry_call`, L20–49)** — **B. EXISTING BUT INCOMPLETE**
  - Không kiểm tra `Budget` / `deadline` giữa các lần sleep retry; `is_retryable()` không bóc `exc.__cause__`; `log.warning` (L46) in trực tiếp `str(e)[:160]` chưa redact.
- **`pricing.py` (`DEFAULT_PRICES`, `estimate_cost`, L13–46)** — **B. EXISTING BUT INCOMPLETE**
  - Chỉ có giá 3 model Gemini; thiếu các model Anthropic khai báo trong `config.py` (`estimate_cost` trả về `None` nếu không tự cấu hình `MODEL_PRICES`).

### 3.3. Guardrails & Cache (`agent/guardrails.py`, `cache.py`)
- **`agent/guardrails.py` (`Budget`, `sanitize_user_input`, `looks_like_injection`, `escape_doc_text`, L12–82)** — **B. EXISTING BUT INCOMPLETE**
  - `llm_exhausted()` và `exhausted()` (L39–58) đọc `llm_calls`, `tool_calls`, `tokens` không giữ `self._lock`.
  - Thiếu `reserve_attempt()` / `reserve_tokens()` cho P0.
  - `orchestrator.py` (`_rag` L337, `_rag_stream` L325) đưa `p.text` vào `<document>` mà **không** gọi `escape_doc_text()` / `looks_like_injection()` như `tools/builtin.py` đã làm.
- **`cache.py` (`AnswerCache`, `is_cacheable_question`, L34–161)** — **C. EXISTING BUT DEFECTIVE**
  - **P0 Cross-User Cache Leak Risk**: `orchestrator.py` (L104, L129, L190, L268) gọi `cache.lookup(question, history)` và `cache.store(...)` không truyền `user_id` vào khóa cache. `_PERSONAL_RE` (L28–29) chỉ bắt đại từ tiếng Việt (`tôi`, `mình`, `em`, `con`), không bắt câu hỏi có mã sinh viên tường minh (vd `SV001`) nếu không đi qua `_USER_BOUND_TOOLS`.
  - **Concurrency / Memory Leak**: `self._pending_vec` (L69, L107, L137) bị đọc/ghi ngoài `self._lock` và không dọn dẹp nếu query không đi tới `store()`. `self.fingerprint()` (L74–80) khởi tạo lười không có lock.

### 3.4. RAG Pipeline, Chunking & Document Management (`src/agentic_rag/retrieval/`, `text.py`)
- **Hybrid Retrieval (`pipeline.py`, `bm25.py`, `embeddings.py`, `reranker.py`, `stores.py`, `pg_store.py`, `text.py`)** — **B. EXISTING BUT INCOMPLETE**
  - Dense + BM25 + RRF (`k=60`) + Rerank (`LexicalReranker` / `CrossEncoderReranker`) + Parent-Child expansion hoạt động tốt ở mức lõi.
  - *Lỗi nhỏ*: `pg_store.py:L84` lọc `if t.isalnum()` làm rơi token có dấu gạch dưới `_` (như `SV_001`); `chunking.py:L122` chỉ giữ overlap nếu câu/đơn vị cuối `<= overlap_chars` (80 ký tự).
- **Document Management (`pipeline.py:L61–76`, `chunking.py:L41–50`)** — **B. EXISTING BUT INCOMPLETE**
  - Chỉ đọc `.md` và `.txt` qua CLI (`ingest_dir`). Thiếu PDF/DOCX/HTML/table parser, thiếu API upload/list/delete/reindex.
  - `ingest_dir` dùng `f.stem` làm `doc_id` (L72) -> trùng tên file ở hai thư mục con sẽ ghi đè nhau, và không xóa tài liệu cũ đã bị xóa khỏi đĩa.
- **Document Versioning** — **D. MISSING**
  - Chưa có `version`, `effective_date`, `superseded_by`, `status` hay truy vấn theo thời điểm hiệu lực.
- **ACL-aware Retrieval** — **D. MISSING**
  - Chưa có metadata phân quyền (`roles`, `departments`, `visibility`) trong front-matter (`parse_front_matter` không parse được YAML list), chưa có filter list-valued trong `match_filters`/`PgVectorStore._where`, và `RAGPipeline.retrieve` chưa nhận `user_context` / ACL.

### 3.5. Evidence, Grounding, Contradiction & Abstention (`agent/evidence.py`, `agent/critic.py`, `agent/orchestrator.py`)
- **`agent/evidence.py` (`EvidenceStore`, L17–76)** — **A. EXISTING AND WORKING**
  - Thread-safe, chống trùng `S1..Sn`, kiểm tra ID trích dẫn tồn tại và bắt buộc trích dẫn khi có evidence.
- **Citation Support Verification (`agent/critic.py:L14–48`, `orchestrator.py:L356–374`)** — **B. EXISTING BUT INCOMPLETE**
  - Kiểm tra tất định chỉ kiểm ID tồn tại (không phát hiện câu bịa đặt nếu đã gắn kèm `[S1]`). `Critic` dùng LLM kiểm groundedness nhưng mặc định **tắt ở route `rag`** (`critic_mode="auto"`), fail-open khi lỗi (L36–38), và cắt đoạn chứng cứ còn 1500 ký tự.
- **Abstention** — **B. EXISTING BUT INCOMPLETE**
  - Từ chối tất định khi không có passage đạt ngưỡng chỉ chạy ở route `rag` (`orchestrator.py:L232–236, L335–336`); route `agent`/`plan` chỉ dựa vào prompt.
- **Contradiction Detection** — **D. MISSING**
  - Chưa có cơ chế phát hiện hoặc giải quyết mâu thuẫn giữa các đoạn tài liệu hoặc giữa dữ liệu tool với quy chế.

### 3.6. Agent Workflow & Tools (`agent/orchestrator.py`, `router.py`, `react.py`, `planner.py`, `fast_steps.py`, `memory.py`, `summarizer.py`, `tools/`)
- **`agent/orchestrator.py` (L59–374)** — **C. EXISTING BUT DEFECTIVE**
  - **Streaming vs. Finalization Desync (L222–265)**: `ask_stream` phát token ra client *trước khi* `_finalize` chạy `strip_unknown`, `Critic.revise`, hoặc gắn `CAVEAT`, làm nội dung stream khác với `done.answer`.
  - Trường hợp câu hỏi rỗng trong `ask_stream` (L177–187) thoát sớm mà không gọi `tracer.flush()`.
- **`agent/router.py` (L25–53)** — **A. EXISTING AND WORKING**
- **`agent/react.py` (L50–144)** — **B. EXISTING BUT INCOMPLETE**
  - Khi LLM trả về `SUBMIT` cùng các tool call khác trong 1 lượt, `SUBMIT` cắt ngang và bỏ qua các tool call còn lại (L72–76); `n_tools` đếm cả các tool call bị chặn bởi loop/budget (L79).
- **`agent/planner.py` (L61–163)** — **C. EXISTING BUT DEFECTIVE**
  - Khi một bước thất bại và `replan()` trả về `None`, vòng lặp `PlanExecutor.run` (L124–142) vẫn chạy các bước phụ thuộc vào bước đã fail (`d in results` kiểm tra có mặt chứ không kiểm tra `status == "ok"`).
  - `parallel_steps=True` (L129–131) làm các `ReActAgent` chạy song song dùng chung `Tracer._cur_group`, `EvidenceStore`, và check-then-charge `Budget.tool_calls` không nguyên tử.
  - `synthesize_stream` (L159–163) không kiểm tra `budget.llm_exhausted()` như `synthesize`.
- **`agent/fast_steps.py` (L24–98)** — **B. EXISTING BUT INCOMPLETE**
  - Mutate trực tiếp `ex.tracer._cur_group` (L35) không an toàn đa luồng khi chạy song song.
- **`agent/memory.py` (`SessionStore`, `PgSessionStore`, L36–159)** — **C. EXISTING BUT DEFECTIVE**
  - **P0 Anonymous Session Hijacking**: `get()` truy xuất theo `session_id` không tự kiểm tra `user_id`; bất kỳ ai biết/đoán `session_id` của phiên ẩn danh (`user_id=None`) đều đọc/ghi tiếp được.
  - **P1 Concurrency**: `PgSessionStore.save()` ghi đè toàn bộ cột `turns` JSONB (nguy cơ lost update nếu 2 request song song trên cùng session); `SessionStore` mặc định là RAM cục bộ không có TTL/eviction.
- **`agent/summarizer.py` (L22–43)** — **B. EXISTING BUT INCOMPLETE**
  - Gọi `llm.chat` (L36) mà không kiểm tra `budget.llm_exhausted()`, có thể vượt trần ngân sách sau khi đã trả lời xong.
- **`tools/base.py` (L18–136)** — **A. EXISTING AND WORKING** (cơ chế `validate_args` cắt bỏ tham số thừa chống LLM giả mạo `student_id` và kiểm tra `ctx.confirm` chặt chẽ `ok is not True`).
- **`tools/builtin.py` (L19–173)** — **C. EXISTING BUT DEFECTIVE**
  - `submit_leave_request` (L152–163) sinh ID `LR-{int(time.time())}` (trùng trong cùng 1 giây), ghi file JSONL cục bộ không có file lock, và lưu dữ liệu nghiệp vụ vào `trace_dir` thay vì PostgreSQL.

### 3.7. Backend API, Security & Human Approval (`app.py`, `confirmations.py`, `ratelimit.py`, `db/schema.sql`)
- **Authentication & Authorization (`app.py` L121–147)** — **C. EXISTING BUT DEFECTIVE (P0)**
  - Tin tưởng hoàn toàn header thô `X-User-Id` do client tự gửi (không có JWT/OAuth2/Session token có chữ ký); `API_KEY` là tùy chọn (`if expected and ...`) và dùng chung một khóa tĩnh nếu bật, không gắn với danh tính/vai trò người dùng (`student`, `staff`, `admin`).
- **Rate Limiting (`ratelimit.py` L12–51)** — **C. EXISTING BUT DEFECTIVE (P0)**
  - `client_key()` ưu tiên `X-Api-Key > X-User-Id > IP`. Khi chưa xác thực `X-User-Id`, kẻ tấn công đổi header `X-User-Id` mỗi request để vượt rate limit. Mặc định tắt (`API_RATE_LIMIT_PER_MIN=0`), chỉ lưu RAM cục bộ.
- **Human Approval Security (`confirmations.py` L15–69, `app.py` L178–201)** — **B. EXISTING BUT INCOMPLETE (P0/P1)**
  - Cơ chế `PendingActions` dùng `secrets.token_hex(8)`, ràng buộc `(user_id, session_id, tool, args)`, một lần dùng (`take`) và TTL là thiết kế tốt.
  - *Gap*: Lưu trong RAM (`self._items`), mất sạch khi restart hoặc chạy nhiều worker; phụ thuộc `user_id` chưa xác thực từ `X-User-Id`; không giới hạn số pending action trên mỗi user.
- **Database Migration** — **D. MISSING**
  - Chỉ có 1 file [db/schema.sql](file:///c:/Users/Admin/PycharmProjects/agentic-rag/db/schema.sql) dùng `CREATE TABLE IF NOT EXISTS`, chưa có cơ chế migration có phiên bản (Alembic hoặc bảng `schema_migrations`).

### 3.8. Observability, Evaluation, Frontend & Deployment
- **`observability.py` (`Tracer`, L100–490)** — **B. EXISTING BUT INCOMPLETE**
  - *Gap P0/P1*: `set_identity` dùng salt cứng `"campusops-trace:"` (L199) dễ bị brute-force ngược lại mã sinh viên (`SV001`..); khi bật `TRACE_CONTENT=1`, tên/GPA/hạnh kiểm không được redact; `self._cur_group` không thread-local khi chạy `parallel_steps=True`.
- **Evaluation (`evaluation.py`, `rag_eval.py`, `online_eval.py`, `eval_report.py`)** — **C. EXISTING BUT DEFECTIVE**
  - `rag_eval.evaluate_row` (L145 vs L152) chạy `app.ask(q)` rồi lại tự gọi `app.pipeline.retrieve(q)` để chấm `contexts`, dẫn đến lệch ngữ cảnh thực tế đối với `agent`/`plan` hoặc query bị router viết lại.
  - `data/eval/rag_eval.jsonl` mới có 40 mẫu trên 4 tài liệu; thiếu kịch bản ACL, versioning, mâu thuẫn, đa lượt, và security tests.
- **Frontend (`frontend/index.html`)** — **B. EXISTING BUT INCOMPLETE**
  - Đã có giao diện thử nghiệm SSE, preset, TTFT/chi phí, link Langfuse, nút xác nhận cơ bản; nhưng là SPA thử nghiệm đơn giản (chưa có login, danh sách lịch sử hội thoại từ DB, quản lý tài liệu, hay Admin Dashboard).
- **Deployment & CI (`Dockerfile`, `docker-compose.yml`, `deploy/docker-compose.prod.yml`, `deploy/Caddyfile`, `.github/workflows/ci.yml`)** — **B. EXISTING BUT INCOMPLETE**
  - Cấu hình Docker + Caddy HTTPS + CI khá bài bản.
  - *Chưa xác minh runtime*: `PgVectorStore`, `PgSessionStore`, `PgStudentRepo`, Langfuse cloud export thật, và deploy VPS thực tế đều **E. NOT VERIFIED** trong phiên audit này.

---

## 4. Bảng tổng hợp phân loại (Phase A)

| Nhóm / Thành phần | Phân loại | Bằng chứng chính |
|---|---|---|
| `config.py`, `factory.py`, `tools/__init__.py`, `tools/base.py`, `agent/router.py`, `agent/evidence.py`, `llm/__init__.py`, `llm/mock.py` | **A. EXISTING AND WORKING** | `config.py`, `factory.py`, `evidence.py`, `tools/base.py`, `test_m0_foundation.py` (12 PASSED) |
| `llm/base.py`, `llm/anthropic_client.py`, `retry.py`, `pricing.py`, `agent/guardrails.py`, `agent/react.py`, `agent/fast_steps.py`, `agent/critic.py`, `agent/summarizer.py`, `students.py`, `retrieval/*`, `confirmations.py`, `observability.py`, `frontend/index.html`, `deploy/*` | **B. EXISTING BUT INCOMPLETE** | Thiếu pre-call token/attempt budget, thiếu pool/lock/thread-local, thiếu upload/PDF, critic tắt trên `rag`, salt tĩnh ở trace, approval chỉ trong RAM |
| `llm/traced.py`, `llm/fallback.py`, `llm/gemini_client.py`, `cache.py`, `agent/orchestrator.py`, `agent/planner.py`, `agent/memory.py`, `tools/builtin.py`, `app.py` (Auth), `ratelimit.py`, `rag_eval.py` | **C. EXISTING BUT DEFECTIVE** | Auth tin `X-User-Id` thô; cache key thiếu `user_id`; rate limit bypass qua header; stream/finalize desync; planner chạy tiếp khi replan `None`; `rag_eval` lấy sai context; `submit_leave_request` ghi JSONL trùng ID |
| Document Versioning, ACL-aware Retrieval, Contradiction Detection, Database Migration (versioned), Admin Dashboard, Backup/Restore scripts | **D. MISSING** | Không có trong `src/`, `db/`, `scripts/` |
| PostgreSQL (`pgvector`, `chat_sessions`, `students`) runtime, Langfuse Cloud export, Docker Compose prod trên VPS, LLM providers thật | **E. NOT VERIFIED** | Sandbox không có Postgres/Internet; test DB/network không chạy được trong sandbox |
