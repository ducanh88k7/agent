# Phase C — Target Architecture & Improvement Roadmap: CampusOps AI

**Ngày lập:** 2026-12-14  
**Đầu vào:** [independent-codebase-audit.md](file:///c:/Users/Admin/PycharmProjects/agentic-rag/docs/audit/independent-codebase-audit.md), [product-gap-analysis.md](file:///c:/Users/Admin/PycharmProjects/agentic-rag/docs/audit/product-gap-analysis.md)  
**Trạng thái:** Đề xuất kiến trúc & kế hoạch triển khai — **Chờ chủ dự án phê duyệt trước khi viết code**.

---

## 1. Kiến trúc Mục tiêu (Target Architecture)

Giữ nguyên mô hình **Modular Monolith (Python + FastAPI + PostgreSQL/pgvector)** — **không** tách Microservices, **không** thêm Kubernetes/MCP/GraphRAG ở giai đoạn P0–P2.

### 1.1. Sơ đồ luồng dữ liệu & ranh giới bảo mật (Data Flow & Security Boundaries)

```
Client (Browser / API Consumer)
   │  HTTPS (Caddy) + Authorization: Bearer <JWT> (hoặc signed token)
   ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ TẦNG API (src/agentic_rag/app.py)                                       │
│  1. auth.py: authenticate_request() -> Principal(user_id, roles, dept)  │
│  2. ratelimit.py: RateLimiter.check(principal.rate_key)  [Boundary #1]  │
│  3. SessionStore / PgSessionStore.get(session_id, owner=principal.id)   │
└──────────────────────────────────┬──────────────────────────────────────┘
                                   │ Principal + Session
                                   ▼
┌─────────────────────────────────────────────────────────────────────────┐
│ TẦNG ORCHESTRATION (orchestrator.py, planner.py, react.py, cache.py)    │
│  - Cache Key = hash(question, acl_scope, user_scope_if_personal)        │
│  - ToolContext(principal, session_id, acl_filter, confirm_cb)           │
│  - Budget (Thread-safe): logical_calls, provider_attempts,              │
│    tokens_used, tokens_reserved, tool_calls              [Boundary #2]  │
└──────────────┬───────────────────────────────────────┬──────────────────┘
               │                                       │
               ▼                                       ▼
┌──────────────────────────────────────┐ ┌────────────────────────────────┐
│ TẦNG LLM BOUNDARY                    │ │ TẦNG DATA & TOOLS              │
│  TracedLLM (logical call + trace)    │ │  ToolRegistry (strip args,     │
│    └─► FallbackLLM                   │ │   require confirm in PG)       │
│         └─► LLMClient.provider_attempt│ │  RAGPipeline.retrieve(         │
│              ├─ budget.reserve()     │ │   query, acl=principal)        │
│              ├─ rate_limit.wait()    │ │   └─► Dense + BM25 (pre-filter │
│              └─ Gemini / Anthropic   │ │       by ACL & active version) │
└──────────────────────────────────────┘ └────────────────────────────────┘
```

### 1.2. Chiến lược thống nhất (Single-Mechanism Strategy)
1. **Một cơ chế Authentication & RBAC duy nhất (`src/agentic_rag/auth.py`)**:
   - Tạo `Principal(user_id: str, roles: tuple[str, ...], department: str | None, is_anonymous: bool)`.
   - Hỗ trợ JWT (HS256/RS256 qua `AUTH_SECRET` hoặc `AUTH_JWKS_URL`) cho production, và chế độ `AUTH_MODE=dev_header` (chỉ bật tường minh khi dev/test cục bộ, **tắt mặc định** khi deploy). Xóa bỏ việc endpoint tự đọc `X-User-Id` thô.
2. **Một cơ chế Budget duy nhất (`src/agentic_rag/agent/guardrails.py`)**:
   - Kế thừa thiết kế [m0-003-budget-design.md](file:///c:/Users/Admin/PycharmProjects/agentic-rag/docs/implementation/m0-003-budget-design.md): `Budget` giữ lock duy nhất cho `logical_calls`, `provider_attempts`, `tokens_used`, `tokens_reserved`, `tool_calls`, `deadline`.
   - `LLMClient.provider_attempt()` là ranh giới duy nhất thực thi 1 HTTP request tới provider (tắt retry ngầm của SDK), kiểm tra `reserve_attempt()` + `reserve_tokens()` trước khi gửi và `reconcile()` sau khi nhận.
3. **Một cơ chế ACL duy nhất (`src/agentic_rag/retrieval/acl.py` hoặc tích hợp `stores.py`/`pg_store.py`)**:
   - `Principal` sinh `ACLFilter(roles, department)`. Mọi truy vấn `MemoryStore` và `PgVectorStore` đều lọc ACL + `status="active"` **trước** khi trộn RRF và rerank.
4. **Một cơ chế Observability & Privacy duy nhất (`src/agentic_rag/observability.py`)**:
   - Dùng `contextvars.ContextVar` cho `_cur_group` để `PlanExecutor` chạy song song không lẫn span.
   - Dùng 1 hàm `redact()` duy nhất cho cả JSONL trace, Langfuse payload, và `retry.py` warning logs; salt hash lấy từ `TRACE_HASH_SALT`.
5. **Chiến lược Persistence & Concurrency**:
   - Đưa `chat_sessions`, `pending_actions`, `leave_requests`, `documents`/`document_versions` về PostgreSQL (có connection pool `psycopg_pool` và migration có phiên bản); chế độ `memory` chỉ giữ cho unit test và demo offline.
   - Dùng `SELECT ... FOR UPDATE` hoặc optimistic version (`version` column) khi cập nhật `chat_sessions` và `pending_actions` (single-use atomic `UPDATE ... WHERE status='pending' RETURNING *`).

---

## 2. Sơ đồ phụ thuộc giữa các Milestone (Dependency Graph)

```
  [M1: Auth & Session/Cache Isolation] ──┬──► [M3: Persistent Approval & DB Foundation]
                                         │              │
  [M2: Budget, Retry, Fallback & Privacy]┼──► [M4: Agent Workflow & Stream Reliability]
                                         │              │
                                         └──► [M5: Document Lifecycle, Versioning & ACL]
                                                        │
                                                        ▼
                                              [M6: Grounding, Contradiction & Eval Fix]
                                                        │
                                                        ▼
                                              [M7: Enterprise Ops, UI, Pool & Backup]
```

**Rủi ro nếu triển khai sai thứ tự:**
- Làm **M5 (ACL Retrieval)** trước **M1 (Auth)** → Sinh viên chỉ cần đổi header `X-User-Id` hoặc role giả là đọc được tài liệu nội bộ của cán bộ.
- Làm **M4 (Parallel Planner / Streaming Fix)** trước **M2 (Budget Reservation & Thread-safe Tracer)** → Chạy song song tiếp tục làm rò rỉ token quá trần và lẫn span trên Langfuse.
- Làm **M3 (Persistent Approval/Leave)** trước khi chốt schema migration → Sẽ phải sửa tay DB nhiều lần hoặc viết lại SQL giữa chừng.

---

## 3. Chi tiết các Milestone (Roadmap)

---

### NHÓM P0 — Security & Core Reliability

#### Milestone M1 (P0): Authentication, RBAC & User/Session/Cache Isolation
- **Objective:** Thay thế hoàn toàn việc tin tưởng `X-User-Id` thô bằng xác thực `Principal`, cô lập tuyệt đối Session và AnswerCache giữa các người dùng.
- **Problems Addressed:** `GAP-P0-01`, `GAP-P0-02`, `GAP-P0-03`, `GAP-P0-07` (phần RateLimit bypass).
- **Files/Modules Expected to Change:**
  - *Mới*: `src/agentic_rag/auth.py`
  - *Sửa*: `src/agentic_rag/app.py`, `src/agentic_rag/agent/memory.py`, `src/agentic_rag/cache.py`, `src/agentic_rag/agent/orchestrator.py`, `src/agentic_rag/ratelimit.py`, `src/agentic_rag/config.py`, `frontend/index.html` (thêm nhập Bearer token / giữ dev mode rõ ràng).
- **Architecture Changes:** Đưa `Principal` vào tầng FastAPI dependency (`Depends(get_principal)`); `SessionStore.get(session_id, owner_id)` bắt buộc kiểm tra chủ sở hữu (từ chối truy cập chéo kể cả phiên ẩn danh nếu không có token phiên); `AnswerCache` nhận `scope_key` và bọc `_pending_vec` + `_fp` trong `_lock`; `RateLimiter.client_key` ưu tiên `principal.user_id` đã xác thực hoặc IP thực, không tin header chưa xác thực.
- **Implementation Tasks:**
  1. Tạo `auth.py` với `Principal`, JWT/HMAC verifier (`AUTH_MODE=jwt|dev_header`), và helper `require_role(...)`.
  2. Cập nhật `app.py` dùng `Depends(get_principal)` cho `/chat`, `/chat/stream`, `/pending`, `/confirm`.
  3. Cập nhật `SessionStore` & `PgSessionStore` kiểm tra `owner_id` ngay trong `get()` và dùng optimistic locking/transaction khi `save()`.
  4. Cập nhật `AnswerCache` thêm `scope_key` (chỉ cache route công khai, bỏ qua nếu có `user_id` hoặc phát hiện mã SV `SV\d+`), sửa race condition `_pending_vec` và `fingerprint()`.
  5. Sửa `ratelimit.py` chỉ dùng khóa đã xác thực hoặc IP, thêm eviction an toàn khi đầy bucket.
- **Dependencies:** Không (Milestone gốc).
- **Risks:** Thay đổi contract gọi API từ `X-User-Id` sang `Authorization: Bearer <token>` có thể làm gãy script test/UI cũ nếu không giữ mode `dev_header` cho môi trường test cục bộ.
- **Unit Tests:** Test JWT hợp lệ/hết hạn/sai chữ ký; test `SessionStore` từ chối sai `owner_id`; test `AnswerCache` không trả hit chéo user và thread-safety `_pending_vec`.
- **Integration Tests:** Test FastAPI `/chat` & `/chat/stream` với 2 user `SV001`, `SV002` và user ẩn danh.
- **Security Tests:** Giả mạo `X-User-Id` khi `AUTH_MODE=jwt` bị `401`; đoán `session_id` người khác bị `403`; xoay vòng header không bypass được `RateLimiter`; query chứa `SV001` không rò sang user khác qua cache.
- **Acceptance Criteria:** 100% endpoint nghiệp vụ đi qua `get_principal`; không tồn tại đường dẫn đọc hồ sơ hay session bằng header chưa xác thực ở chế độ production.
- **Definition of Done:** Toàn bộ unit/integration/security tests mới PASS; tài liệu `docs/implementation/` cập nhật; không làm gãy test M0.

---

#### Milestone M2 (P0): Provider Attempt Budget, Token Reservation, Retry/Fallback & Trace Privacy
- **Objective:** Đảm bảo `MAX_LLM_CALLS`, `MAX_TOTAL_TOKENS`, `TIMEOUT_S` là hard-cap thực sự ở cấp HTTP attempt; đồng nhất lỗi adapter; bịt kín lỗ hổng privacy trong trace và prompt injection ở route `rag`.
- **Problems Addressed:** `GAP-P0-04`, `GAP-P0-05`, `GAP-P0-06`.
- **Files/Modules Expected to Change:**
  - *Sửa*: `src/agentic_rag/agent/guardrails.py`, `src/agentic_rag/llm/base.py`, `src/agentic_rag/llm/traced.py`, `src/agentic_rag/llm/fallback.py`, `src/agentic_rag/llm/gemini_client.py`, `src/agentic_rag/llm/anthropic_client.py`, `src/agentic_rag/retry.py`, `src/agentic_rag/observability.py`, `src/agentic_rag/agent/orchestrator.py`.
- **Architecture Changes:** Triển khai **Central Provider-Attempt Execution Boundary** theo [m0-003-budget-design.md](file:///c:/Users/Admin/PycharmProjects/agentic-rag/docs/implementation/m0-003-budget-design.md): `Budget` bổ sung `provider_attempts`, `tokens_reserved`, `reserve_attempt()`, `reconcile()`, mọi đọc/ghi đều qua `self._lock`. `FallbackLLM` và `retry_call` không tự mở vòng lặp riêng mà đi qua boundary nhận `Budget`. `Tracer` dùng `TRACE_HASH_SALT` và `contextvars` cho `_cur_group`; `orchestrator._rag`/`_rag_stream` gọi `escape_doc_text()`.
- **Implementation Tasks:**
  1. Nâng cấp `Budget` (thread-safe read/write + `reserve_attempt` + `reserve_tokens` + `reconcile`) và sửa `Usage.add` tránh double-charge.
  2. Hợp nhất `RetryPolicy` + `FallbackLLM` + `LLMClient.provider_attempt` để mỗi HTTP attempt đều xin quota và ghi nhận đầy đủ cả retry thất bại ở primary.
  3. Chuẩn hóa `GeminiClient` (giữ `status_code`/`retryable`, không fallback stream sau khi đã phát chunk) và `AnthropicClient` (bọc `anthropic.APIError` thành `LLMError`).
  4. Sửa `TracedLLM.chat_stream` (lock đọc budget, ghi đúng model fallback và `trace_label`).
  5. Nâng cấp `Tracer` (salt từ env, redact thêm tên/GPA khi `TRACE_CONTENT=1`, `ContextVar` cho `_cur_group`), redact log ở `retry.py`, và gọi `escape_doc_text()` trong `orchestrator._rag*`.
- **Dependencies:** Độc lập với M1 (có thể làm song song hoặc ngay sau M1).
- **Risks:** Tắt/giới hạn retry ngầm của Google GenAI / Anthropic SDK cần kiểm tra kỹ signature của từng SDK để không gây lỗi tham số.
- **Unit Tests:** Test `MAX_LLM_CALLS=2` không bao giờ phát >2 HTTP attempts kể cả khi primary + fallback đều lỗi 503; test 4 luồng song song không vượt `MAX_TOTAL_TOKENS`; test `GeminiClient._chat_stream` không lặp chunk; test `Tracer` redaction & salt.
- **Integration Tests:** Test `AgenticRAG.ask` với `MockLLM` mô phỏng 503 + fallback + budget exhaustion.
- **Security Tests:** Test injection `</document><system>...` qua route `rag` được escape; test không lọt `sk-...`, tên/GPA sinh viên, hoặc chuỗi `str(e)` chứa key vào log/trace.
- **Acceptance Criteria:** Tổng số provider HTTP attempts thực tế luôn `<= max_llm_calls`; `tokens_used + tokens_reserved <= max_total_tokens` dưới tải song song.
- **Definition of Done:** Tất cả test M0 + test mới PASS; không tăng số lượng dependency ngoài.

---

#### Milestone M3 (P0/P1): Persistent Approval Workflow & Database Migration Foundation
- **Objective:** Đưa `PendingActions` và `submit_leave_request` từ RAM / file JSONL cục bộ lên PostgreSQL với tính nguyên tử (single-use, idempotent) và khởi tạo cơ chế migration có phiên bản.
- **Problems Addressed:** `GAP-P0-07` (persistence), `GAP-P2-01` (nền tảng migration).
- **Files/Modules Expected to Change:**
  - *Mới*: `db/migrations/001_init.sql`, `db/migrations/002_workflow_tables.sql` (hoặc cấu trúc migration gọn bằng Python + SQL `schema_migrations`), `src/agentic_rag/db.py` (quản lý pool & runner).
  - *Sửa*: `src/agentic_rag/confirmations.py`, `src/agentic_rag/tools/builtin.py`, `src/agentic_rag/app.py`, `db/schema.sql`.
- **Architecture Changes:** Tạo giao diện `PendingActionStore` (implementations: `MemoryPendingActionStore` cho unit test và `PgPendingActionStore` cho production). Bảng `pending_actions` và `leave_requests` dùng `UUID` / `secrets.token_hex(8)` + `idempotency_key` để chống double-submit và race condition khi `/confirm` được gọi đồng thời 2 lần.
- **Implementation Tasks:**
  1. Thiết kế bộ migration runner đơn giản không thêm dependency nặng (hoặc Alembic nếu được duyệt) với bảng `schema_migrations`.
  2. Tạo bảng `pending_actions` (có `expires_at`, `status`, `user_id` bắt buộc, giới hạn tối đa pending/user) và `leave_requests`.
  3. Implement `PgPendingActionStore.take()` dùng `UPDATE ... WHERE action_id=%s AND user_id=%s AND status='pending' AND expires_at > NOW() RETURNING *`.
  4. Chuyển `submit_leave_request` sang ghi `leave_requests` trong DB (hoặc repo interface giống `StudentRepository`).
- **Dependencies:** **M1** (vì `pending_actions` gắn `user_id` đã xác thực).
- **Risks:** Migration trên DB đang có dữ liệu dev cũ cần dùng `IF NOT EXISTS` an toàn, không phá hủy bảng `students`, `leave_history`, `chat_sessions`.
- **Unit Tests:** Test `PendingActionStore` chống dùng lại 2 lần (`take` đồng thời bằng 2 thread), hết hạn TTL, giới hạn số lượng pending/user.
- **Integration Tests:** Test `/chat` tạo pending action -> khởi tạo lại app instance mới -> `/confirm` vẫn thực thi thành công trên Postgres.
- **Security Tests:** User B gọi `/confirm` với `action_id` của User A bị `404`/`403`; replay `/confirm` lần 2 bị từ chối.
- **Acceptance Criteria:** Restart API hoặc chạy 2 uvicorn workers không làm mất `pending_actions` hay `leave_requests`; double-click `/confirm` chỉ thực thi đúng 1 lần.
- **Definition of Done:** Unit + Postgres integration + security tests PASS (trạng thái Postgres runtime được xác minh thật).

---

### NHÓM P1 — RAG & Agent Intelligence

#### Milestone M4 (P1): Agent Workflow & Streaming Reliability
- **Objective:** Khắc phục triệt để các lỗi logic điều phối Agent, Planner và đồng bộ kết quả giữa Streaming SSE với `_finalize()`.
- **Problems Addressed:** `GAP-P1-06`, `GAP-P1-04` (phần streaming desync).
- **Files/Modules Expected to Change:**
  - *Sửa*: `src/agentic_rag/agent/planner.py`, `src/agentic_rag/agent/react.py`, `src/agentic_rag/agent/fast_steps.py`, `src/agentic_rag/agent/orchestrator.py`, `src/agentic_rag/agent/summarizer.py`.
- **Architecture Changes:**
  - `PlanExecutor.run`: kiểm tra `results[d].status == "ok"` cho mọi `depends_on`; nếu có dependency `failed` và `replan` trả `None`, đánh dấu bước sau `skipped` và chuyển sang tổng hợp với thông báo thiếu dữ liệu.
  - `ask_stream`: thực thi kiểm tra trích dẫn / cảnh báo nhất quán (ví dụ stream kèm sự kiện `revision` / `warning` hoặc buffer theo câu trước khi phát nếu `critic_mode` bật), đảm bảo mọi nhánh (kể cả câu hỏi rỗng) đều gọi `tracer.flush()`.
  - `ReActAgent`: không bỏ qua các tool call hợp lệ đứng trước `SUBMIT` trong cùng 1 lượt (hoặc tách rõ quy tắc 1 lượt); `n_tools` chỉ đếm tool thực thi; `synthesize_stream` và `maybe_summarize` kiểm tra `budget.llm_exhausted()`.
- **Implementation Tasks:**
  1. Sửa `PlanExecutor.run` kiểm tra `status == "ok"` và đồng bộ `EvidenceStore` / `Budget` khi `parallel_steps=True`.
  2. Sửa `synthesize_stream` và `maybe_summarize` tôn trọng `budget.llm_exhausted()`.
  3. Sửa `ReActAgent` xử lý `SUBMIT` đồng thời với tool calls và bộ đếm `n_tools`.
  4. Sửa `ask_stream` đảm bảo `tracer.flush()` luôn chạy (`try/finally`) và đồng bộ hóa kết quả `_finalize` với UI stream.
- **Dependencies:** **M2** (Budget thread-safe & `ContextVar` trong `Tracer`).
- **Risks:** Buffer toàn bộ stream để chờ `Critic` sẽ làm tăng TTFT; cần chọn giải pháp phát token kèm sự kiện `final_revision` / `caveat` ở UI để vừa giữ TTFT thấp vừa không sai lệch kết quả cuối.
- **Unit Tests:** Test `PlanExecutor` không chạy bước phụ thuộc khi bước trước fail và `replan` trả `None`; test `ask_stream` luôn gọi `tracer.flush()`; test `maybe_summarize` không gọi LLM khi hết budget.
- **Integration Tests:** Test end-to-end `ask_stream` với `PARALLEL_STEPS=true` và `Critic` sửa câu trả lời.
- **Security Tests:** Test prompt XML escaping trong `planner.py` và `critic.py`.
- **Acceptance Criteria:** Không có bước nào chạy trên dữ liệu dependency `failed`; `done.answer` và nội dung hiển thị trên UI sau stream khớp 100%.
- **Definition of Done:** Toàn bộ unit & integration tests PASS.

---

#### Milestone M5 (P1): Document Lifecycle, Versioning & ACL-aware Retrieval
- **Objective:** Nâng cấp pipeline tài liệu lên chuẩn Enterprise: quản lý vòng đời tài liệu, đa định dạng, phiên bản/hiệu lực, và truy xuất có lọc quyền ACL từ gốc.
- **Problems Addressed:** `GAP-P1-01`, `GAP-P1-02`, `GAP-P1-03`.
- **Files/Modules Expected to Change:**
  - *Mới*: `src/agentic_rag/retrieval/loaders.py` (PDF/DOCX/MD/TXT), bảng `documents` & `document_versions` trong DB migration.
  - *Sửa*: `src/agentic_rag/retrieval/chunking.py`, `src/agentic_rag/retrieval/pipeline.py`, `src/agentic_rag/retrieval/stores.py`, `src/agentic_rag/retrieval/pg_store.py`, `src/agentic_rag/tools/builtin.py`, `src/agentic_rag/agent/orchestrator.py`, `src/agentic_rag/app.py`.
- **Architecture Changes:**
  - `doc_id` dùng đường dẫn tương đối chuẩn hóa (không dùng `f.stem`); `ingest_dir` hỗ trợ đồng bộ xóa file đã gỡ khỏi đĩa.
  - Front-matter & schema chunk bổ sung `allowed_roles: list[str]`, `allowed_departments: list[str]`, `version: str`, `effective_from: date`, `status: active|archived`.
  - `RAGPipeline.retrieve(query, ..., acl: ACLFilter | None)` ép lọc ACL và `status="active"` ở **cả** `dense_search` và `sparse_search` trong `MemoryStore` và `PgVectorStore` (pre-filter).
  - Thêm endpoint quản trị tài liệu (`POST /admin/docs`, `GET /admin/docs`, `DELETE /admin/docs/{doc_id}`) bảo vệ bởi `require_role("admin", "staff")`.
- **Implementation Tasks:**
  1. Sửa `parse_front_matter` hỗ trợ YAML list và metadata versioning/ACL; sửa `chunking.py` xử lý overlap ổn định.
  2. Tạo `loaders.py` (tận dụng chuẩn hóa đầu vào, kiểm tra kỹ trước khi thêm dependency parser PDF/DOCX — chỉ thêm khi được duyệt).
  3. Mở rộng `match_filters` (`MemoryStore`) và `_where` (`PgVectorStore`) hỗ trợ lọc mảng ACL (`allowed_roles && user_roles`) và `status='active'`.
  4. Truyền `Principal` từ `ToolContext` vào `search_documents` và `orchestrator._rag*`.
  5. Sửa `ingest_dir` (không ghi đè trùng tên, prune file đã xóa) và bổ sung API `/admin/docs`.
- **Dependencies:** **M1** (Auth/RBAC `Principal`), **M3** (Migration DB).
- **Risks:** Thêm thư viện parse PDF/DOCX làm tăng kích thước Docker image; cần thống nhất thư viện nhẹ (vd `pypdf`/`python-docx`) khi xin duyệt.
- **Unit Tests:** Test `match_filters` với list ACL; test `doc_id` không đè khi 2 thư mục có file cùng tên; test versioning chỉ lấy bản `active`.
- **Integration Tests:** Test ingest 2 phiên bản tài liệu + kiểm tra `PgVectorStore` pre-filter trả đúng bản `active` và đúng quyền.
- **Security Tests:** User role `student` hỏi nội dung chỉ nằm trong tài liệu `allowed_roles: ["staff"]` → kết quả retrieval rỗng và LLM từ chối trả lời (abstention).
- **Acceptance Criteria:** Tài liệu ngoài quyền hạn không bao giờ xuất hiện trong `EvidenceStore` hay `Passage`.
- **Definition of Done:** Unit + Integration + ACL Security tests PASS.

---

#### Milestone M6 (P1): Citation Verification, Contradiction Detection, Abstention & Evaluation Fix
- **Objective:** Nâng độ tin cậy câu trả lời (không bịa trích dẫn, phát hiện mâu thuẫn, từ chối nhất quán ở mọi route) và sửa bộ đánh giá RAG + mở rộng bộ test chuẩn.
- **Problems Addressed:** `GAP-P1-04`, `GAP-P1-05`, `GAP-P1-07`.
- **Files/Modules Expected to Change:**
  - *Sửa*: `src/agentic_rag/agent/critic.py`, `src/agentic_rag/agent/orchestrator.py`, `src/agentic_rag/rag_eval.py`, `src/agentic_rag/eval_report.py`, `data/eval/rag_eval.jsonl`.
  - *Mới*: `tests/test_security.py`, bổ sung kịch bản eval.
- **Architecture Changes:**
  - Bật `Critic` kiểm tra claim-support & phát hiện mâu thuẫn (`contradictions` field trong `Verdict`) cho cả route `rag` khi câu trả lời có số liệu/quy chế; khi `Critic` lỗi (fail), gắn `CAVEAT` thay vì im lặng `pass`.
  - Bổ sung kiểm tra abstention ở cuối route `agent` và `plan`: nếu các tool tìm tài liệu đều trả về rỗng và không có dữ liệu sinh viên hợp lệ, ép từ chối an toàn.
  - `Answer` (hoặc `rag_eval`) lưu `contexts` thực tế từ `EvidenceStore` để `rag_eval.evaluate_row` chấm đúng bằng chứng mà LLM đã đọc.
- **Implementation Tasks:**
  1. Nâng cấp `Critic` phát hiện mâu thuẫn giữa các `[S#]` và đổi cơ chế fail-open thành gắn cảnh báo minh bạch.
  2. Đồng bộ abstention cho `agent`/`plan` khi `EvidenceStore` rỗng ở các truy vấn tra cứu quy chế.
  3. Sửa `rag_eval.evaluate_row` dùng đúng `ans.sources` / `EvidenceStore` contexts từ `app.ask`; sửa bug key trùng ở `eval_report.py:L39`.
  4. Mở rộng `data/eval/rag_eval.jsonl` (thêm test mâu thuẫn, phiên bản cũ/mới, ACL, hội thoại đa lượt) và viết `tests/test_security.py`.
- **Dependencies:** **M4**, **M5**.
- **Risks:** Bật `Critic` cho route `rag` làm tăng 1 LLM call (`fast_model`) và tăng độ trễ tổng; cần cấu hình ngưỡng/chế độ hợp lý để không ảnh hưởng TTFT của câu trả lời đầu.
- **Unit Tests:** Test phát hiện mâu thuẫn giữa 2 đoạn nguồn; test `rag_eval` lấy đúng contexts từ `AgenticRAG.ask`.
- **Integration Tests:** Chạy `eval-rag` trên tập mở rộng với `MockLLM`/model thật.
- **Security Tests:** Tổng hợp `tests/test_security.py` kiểm tra toàn bộ các ca P0/P1.
- **Acceptance Criteria:** `rag_eval` đo đúng contexts thực tế; tỷ lệ câu trả lời không nguồn hoặc bỏ qua mâu thuẫn giảm rõ rệt trên golden set.
- **Definition of Done:** `pytest` + `eval-rag` PASS và có báo cáo đánh giá lưu lại.

---

### NHÓM P2 — Enterprise Operations

#### Milestone M7 (P2): Web App Hoàn chỉnh, Admin Dashboard, Connection Pool, Backup & Monitoring
- **Objective:** Hoàn thiện trải nghiệm sản phẩm web, tối ưu kết nối PostgreSQL, công cụ sao lưu/khôi phục, quản lý chi phí và quy trình vận hành thực tế.
- **Problems Addressed:** `GAP-P2-02` đến `GAP-P2-08`.
- **Files/Modules Expected to Change:**
  - *Mới*: `scripts/backup.ps1` / `scripts/backup.sh`, `scripts/restore.sh`, tài liệu vận hành.
  - *Sửa*: `src/agentic_rag/students.py`, `src/agentic_rag/agent/memory.py`, `src/agentic_rag/retrieval/pg_store.py`, `src/agentic_rag/pricing.py`, `src/agentic_rag/app.py`, `frontend/index.html` (hoặc tách cấu trúc JS/CSS sạch hơn), `.github/workflows/ci.yml`.
- **Architecture Changes:** Dùng chung `psycopg_pool.ConnectionPool` ở `db.py` cho `PgStudentRepo`, `PgSessionStore`, `PgVectorStore`, `PgPendingActionStore`; sửa lỗi `pg_store.py:L84` lọc token FTS giữ dấu `_`; thêm endpoint `/sessions` (liệt kê lịch sử hội thoại theo `Principal`), `/admin/metrics` (TTFT p50/p95, chi phí ngày, tỷ lệ lỗi); cập nhật bảng giá Anthropic trong `pricing.py`.
- **Implementation Tasks:**
  1. Tích hợp `psycopg_pool` và sửa `_fts` trong `pg_store.py`.
  2. Thêm API `/sessions`, `/sessions/{id}` và nâng cấp Web UI (đăng nhập, lịch sử hội thoại, Source Viewer, Approval UI, Admin tab cho role `admin`).
  3. Cập nhật `pricing.py` và thêm báo cáo chi phí/latency.
  4. Viết script backup/restore Postgres (`pg_dump`/`pg_restore`) + `runs/` và kiểm thử phục hồi.
  5. Bổ sung bước smoke check Docker + DB trong CI/staging.
- **Dependencies:** **M1–M6**.
- **Risks:** Nếu UI phình to thành ứng dụng nhiều màn hình, viết thuần 1 file HTML sẽ khó bảo trì — có thể tách ES modules tĩnh không cần build step nặng, hoặc cân nhắc framework nhẹ nếu cần thiết.
- **Unit Tests:** Test `pricing.py` đủ model; test `_fts` giữ `SV_001` / `2025_2026`.
- **Integration Tests:** Test connection pool dưới concurrency; test API `/sessions` và `/admin/*` phân quyền; test script backup -> drop -> restore.
- **Security Tests:** User thường gọi `/admin/*` bị `403`; user A gọi `/sessions/{id_cua_B}` bị `403`.
- **Acceptance Criteria:** Toàn bộ stack chạy qua Docker Compose prod, có HTTPS, backup/restore chạy thành công, test Postgres & Langfuse thực tế chuyển từ `NOT VERIFIED` sang `VERIFIED`.
- **Definition of Done:** Đủ 6 tài liệu nghiệm thu cuối cùng (Architecture, API, Security, Evaluation Report, Deployment Guide, Product Readiness Checklist).

---

## 4. Các quyết định kiến trúc cần chủ dự án phê duyệt trước khi code

1. **Cơ chế Authentication ở M1 (`auth.py`)**: Chọn giữa **JWT tự ký (`AUTH_SECRET` HS256)** tích hợp sẵn trong FastAPI (có endpoint `/auth/login` demo hoặc nhận JWT từ trường) hay **Reverse-proxy auth**? (Khuyến nghị: JWT HS256/RS256 trong `auth.py` + giữ chế độ `AUTH_MODE=dev_header` chỉ bật khi test nội bộ).
2. **Migration DB ở M3**: Dùng **SQL migration runner nhẹ tự viết** (`db/migrations/*.sql` + bảng `schema_migrations`, 0 dependency mới) hay thêm **Alembic** (thêm dependency vào `requirements.txt`)?
3. **Thư viện đọc PDF/DOCX ở M5**: Có đồng ý thêm package (như `pypdf`, `python-docx`) vào `requirements.txt` ở Milestone M5 không?
4. **Hành vi Streaming khi có `Critic` ở M4**: Chọn giữ TTFT thấp (stream token ngay, nếu `_finalize` có chỉnh sửa/cảnh báo thì gửi event `revision`/`caveat` để UI cập nhật) hay buffer lại kiểm tra xong mới stream?

---

## 5. Phạm vi đề xuất cho bước Implementation đầu tiên

Đề xuất bắt đầu theo đúng thứ tự ưu tiên **P0**: duyệt **Milestone M1 (Auth, RBAC, Session & Cache Isolation)** hoặc **M1 + M2** làm hai đợt tuần tự, áp dụng đủ quy trình dạy học 7 bước cho từng task.
