# M0.2 – Repository Integrity and Baseline Audit

- **Trạng thái**: Audit only. Không triển khai migration; không sửa source, test, Docker, env, schema hay dữ liệu.
- **Ngày**: 2026-12-17.
- **Repository**: `C:\Users\Admin\PycharmProjects\agentic-rag`.
- **Mốc tham chiếu**: sau khi M0.1 được chấp nhận và F-23 đã được sửa bằng cách khôi phục `src/agentic_rag/llm/traced.py` từ `HEAD`.
- **Quy ước**: Không đọc nội dung `.env` thật. Không chạy integration test PostgreSQL khi `PG_TEST_DSN` trỏ tới database chưa xác minh. Mọi kết luận thiếu bằng chứng được ghi `UNKNOWN / NEEDS VERIFICATION`.

---

## 0. Phạm vi và phương pháp

Đã thực hiện:

- Đọc `git status --short`, `git diff --stat`, `git diff --name-status`, `git ls-files` và danh sách untracked (`git ls-files --others --exclude-standard`).
- Quét AST các file Python trong `src/`, `tests/`, `scripts/` và root (`82` file) để tìm import local không resolve được trên filesystem hiện tại.
- Đọc trực tiếp implementation của student repository, session store, pending actions, leave request tool, RAG store, pipeline, tracer, DB schema, Compose files và cấu hình môi trường.
- Chạy lại full test suite với `PG_TEST_DSN=""` để xác nhận baseline và liệt kê lý do skip. Không chạy test có SQL phá huỷ trên database thật.

Không thực hiện: `git reset`, `git clean`, checkout/restore diện rộng, xoá/đổi tên file, commit/push, thay đổi schema, Docker, env hoặc dữ liệu.

---

## 1. Repository state summary

| Hạng mục | Kết quả tại thời điểm audit |
|---|---|
| Modified tracked files | **18** |
| Deleted tracked files | **0** (`git diff --name-status` chỉ có `M`) |
| Untracked entries | `21` entry từ `git status --short` (bao gồm thư mục gộp `docs/architecture/`, `docs/audit/`, `skills/`) |
| Diff summary | `18 files changed, 214 insertions(+), 99 deletions(-)` |
| F-23 | **Resolved**: `src/agentic_rag/llm/traced.py` hiện là tracked file, nội dung sạch so với `HEAD` |
| Duplicate/misplaced module | `src/agentic_rag/tools/traced.py` là bản copy untracked của `llm/traced.py`, nhưng import relative sai package |
| Missing local module | 1 trường hợp: `src/agentic_rag/tools/traced.py:13` → `from .fallback import ...`; không có `agentic_rag.tools.fallback` |
| Full test baseline | **185 passed, 11 skipped, 2 warnings** |

Điểm quan trọng: working tree đang **dirty có chủ đích**. Các file modified/untracked là công việc hiện có của người dùng; audit không được coi chúng là rác và không được xoá/ghi đè. Đặc biệt, `src/agentic_rag/auth.py` và `src/agentic_rag/authorization.py` đang untracked nhưng được `app.py` import; nếu chỉ commit các file tracked, API sẽ gãy import.

---

## 2. Các file modified / untracked / deleted quan trọng

### 2.1 Modified tracked files

`git diff --name-status` chỉ trả về trạng thái `M` cho các file sau:

| Nhóm | File | Ý nghĩa quan sát được |
|---|---|---|
| Config/docs | `.env.example`, `README.md`, `pyproject.toml`, `requirements.txt` | Bổ sung cấu hình JWT/RBAC (`APP_ENV`, `AUTH_MODE`, `AUTH_SECRET`, `AUTH_ISSUER`, `AUTH_AUDIENCE`, `RBAC_ROLE_BINDINGS`); thêm dependency `PyJWT>=2.8,<3`. |
| Deployment | `docker-compose.yml`, `deploy/docker-compose.prod.yml` | Bỏ `API_KEY`; prod thay bằng `APP_ENV=production`, `AUTH_MODE=jwt` và các biến `AUTH_*`; bỏ `TRUST_PROXY=1`. Compose vẫn giữ `SESSION_STORE=postgres`. |
| UI | `frontend/index.html`, `tests/js/console_smoke.js` | Demo frontend nhận JWT thủ công; smoke test được cập nhật theo luồng xác thực. |
| Source | `src/agentic_rag/app.py`, `src/agentic_rag/ratelimit.py`, `src/agentic_rag/agent/orchestrator.py`, `src/agentic_rag/tools/base.py`, `src/agentic_rag/tools/builtin.py` | API enforce JWT/RBAC; rate limiter đổi sang IP-only; tools có permission; orchestrator truyền principal. |
| Tests | `tests/conftest.py`, `tests/test_api_extras.py`, `tests/test_bench.py`, `tests/test_demo_and_api.py` | Thêm fixture JWT/bearer headers; test 429 dùng fake clock deterministic (M0.1). |
| Scripts | `scripts/bench.py` | Cập nhật theo auth/API. |

Không có file tracked nào bị xoá. `src/agentic_rag/llm/traced.py` không còn dòng `D` trong `git status`, và `git diff --exit-code -- src/agentic_rag/llm/traced.py` sạch.

### 2.2 Untracked files/directories cần bảo toàn

| Nhóm | Đường dẫn | Ghi chú |
|---|---|---|
| Source auth | `src/agentic_rag/auth.py`, `src/agentic_rag/authorization.py` | Được import trực tiếp bởi `app.py` và `tools/builtin.py`; hiện diện trên disk nên test chạy được. Chưa có trong `HEAD`. |
| Duplicate module | `src/agentic_rag/tools/traced.py` | Không có lịch sử commit; nội dung sau normalize CRLF/LF **bằng 100%** `llm/traced.py` (7742 ký tự). Không có consumer nào import `agentic_rag.tools.traced`. |
| Tests auth | `tests/test_auth.py`, `tests/test_authorization.py` | Bao phủ JWT, ambiguous identity, RBAC và IP-only rate-limit identity. |
| Docs thiết kế có sẵn | `docs/architecture/postgresql_migration_audit.md`, `docs/architecture/postgresql_migration_roadmap.md`, `docs/audit/*.md`, `docs/implementation/m1-001-*.md` | Audit/roadmap trước đó; vẫn ở trạng thái design-only, chờ phê duyệt. Bản audit M0.2 này được tạo mới trong cùng thư mục `docs/architecture/`. |
| Patch/notes/lab | `APPLY.md`, `APPLY_RICHER_TRACE.md`, `APPLY_VISUAL.md`, `ENV_FOR_EXPERIMENTS.md`, `latency_probe.py`, `latency_test.py`, `test_req.json`, `skills/langfuse/`, `.idea/vcs.xml` | Có thể là artifact thử nghiệm hoặc công việc đang dở. `UNKNOWN / NEEDS VERIFICATION`; không xoá. |

### 2.3 Duplicate, sai vị trí và import bị gãy

- `git ls-files -- src/agentic_rag/llm/traced.py src/agentic_rag/tools/traced.py` chỉ trả về `src/agentic_rag/llm/traced.py`, xác nhận bản `tools/` là untracked.
- Các consumer vẫn dùng đường dẫn cũ:
  - `src/agentic_rag/agent/orchestrator.py:17` → `from ..llm.traced import TracedLLM`
  - `tests/test_m0_foundation.py:15`
  - `tests/test_trace_enrichment.py:6`
- Bản `tools/traced.py` giữ relative import của package `llm`:
  - `tools/traced.py:13` → `from .fallback import last_fallback_model` → `ModuleNotFoundError: agentic_rag.tools.fallback`
  - `tools/traced.py` cũng dùng `from .base import Usage`, trong khi `tools/base.py` không định nghĩa `Usage`.
- Kết luận: đây là bản copy đặt sai package, **không phải module đang được hệ thống dùng**. Không đủ bằng chứng để kết luận đây là rename có chủ đích hay bản nháp; cần người dùng xác nhận (`UNKNOWN / NEEDS VERIFICATION`).

### 2.4 Thay đổi cấu hình/documentation đáng chú ý

- `README.md` mô tả API fail-closed với JWT, không dùng `X-User-Id`/`API_KEY` để xác thực, và cảnh báo rate limiter hiện dùng IP connection trực tiếp, bỏ qua `X-Forwarded-For`.
- `ratelimit.py:1` đổi docstring thành `Process-local token bucket; pre-auth keys use only the direct socket peer IP` và `client_key()` chỉ trả `ip:<host>` (`ratelimit.py:40-41`). Đây là policy hiện tại, được test `tests/test_auth.py:120-127` khẳng định.
- `tests/conftest.py:19-41` thêm fixtures `auth_env` và `bearer_headers`; `settings` fixture (`conftest.py:44-49`) vẫn ép mock LLM, hash embedding, memory vector store, JSON student source, memory session store.

---

## 3. Architecture persistence inventory

### 3.1 Bảng tồn kho

| Domain | Backend hiện tại | Implementation / bằng chứng | PG? | Ghi chú |
|---|---|---|---|---|
| Hồ sơ sinh viên | **JSON file** mặc định; PG tuỳ chọn | `Settings.students_path="data/students.json"`, `student_source="json"` (`config.py:58-59,110-111`); `JsonStudentRepo` (`students.py:14-19`); `PgStudentRepo` (`students.py:22-47`); selector `make_student_repo()` (`students.py:50-55`) | Tuỳ chọn | `STUDENT_SOURCE=postgres` mới dùng PG. `STUDENTS_DATABASE_URL` cho phép DSN chỉ-đọc riêng (`config.py:60,112`; `students.py:52`). |
| Lịch sử bảo lưu của hồ sơ | JSON `leave_history[]` **hoặc** bảng PG `leave_history` | `schema.sql:17-23`; `PgStudentRepo.get()` đọc `leave_history` (`students.py:38,45-46`) | Tuỳ chọn | Cùng nguồn với student repo. Không phải bảng lưu đơn bảo lưu đã xác nhận. |
| Session/hội thoại | **RAM** mặc định; PG tuỳ chọn | `SessionStore._s` (`agent/memory.py:73-87`); `PgSessionStore` (`agent/memory.py:90-150`); factory `make_session_store()` (`agent/memory.py:153-159`); bảng `chat_sessions` (`schema.sql:27-33`, runtime DDL `memory.py:99-111`) | Tuỳ chọn | Compose dev/prod đều set `SESSION_STORE=postgres` (`docker-compose.yml:32`; `deploy/docker-compose.prod.yml:30`). `PgSessionStore.save()` ghi đè toàn bộ cột `turns` jsonb (`memory.py:117-123`) → last-write-wins. |
| Approval / pending actions | **RAM process-local**, không PG | `PendingActions._items` + `threading.Lock` (`confirmations.py:27-58`); module-level `_pending` (`app.py:64`); `/pending` và `/confirm` dùng store này | Không | Mất khi restart; không chia sẻ giữa worker; `take()` xoá item trước khi execute (`confirmations.py:50-58`). |
| Đơn bảo lưu sau xác nhận | **File JSONL** `runs/leave_requests.jsonl` | `make_leave_request_tool()` tạo ID `LR-{time.time()}` rồi append (`tools/builtin.py:153-159`); tool chỉ đăng ký khi `ENABLE_WRITE_TOOLS=1` (`tools/builtin.py:168-175`; mặc định `config.py:86,134`) | Không | Không có bảng `leave_requests`, không có trạng thái executed/failed, result, actor hay idempotency key. |
| RAG parents/chunks/embeddings | **`.index/` files** mặc định; PG + pgvector tuỳ chọn | `VECTOR_STORE=memory` (`config.py:53,105`); `MemoryStore.save()` ghi `chunks.json`, `parents.json`, `meta.json`, `vectors.npy` (`stores.py:132-151`); `PgVectorStore` (`pg_store.py:20-118`); selector `build_pipeline()` (`retrieval/__init__.py:6-18`) | Tuỳ chọn | `PgVectorStore` tự `CREATE EXTENSION`, tạo `rag_meta`, `rag_parents`, `rag_chunks` và index HNSW/GIN lúc runtime (`pg_store.py:26-44`). |
| RAG document metadata | Front-matter + metadata jsonb/file | `parse_front_matter()` (`chunking.py:11,41-50`); `Parent.metadata`/`Chunk.metadata` (`chunking.py:17-34`); `rag_meta['index']` (`pg_store.py:113-118`) hoặc `.index/meta.json` (`stores.py:139`) | Một phần | Chưa có bảng `documents`/`document_versions`, checksum, source_uri, status, ACL. |
| Nguồn tài liệu ingest | File `.md`/`.txt` trong `data/docs` | `cli ingest` (`cli.py:35,84-88`); `RAGPipeline.ingest_dir()` (`pipeline.py:68-76`) | Không | Không tìm thấy code ingest PDF/DOCX. `UNKNOWN / NEEDS VERIFICATION`: cần xác nhận sản phẩm có tài liệu nhị phân thật không. |
| Audit trail nghiệp vụ | **Không có implementation** | Không có bảng audit; `/confirm` không ghi result (`app.py` quanh endpoint confirm) | Không | Trace JSONL là telemetry, không thay thế audit log. |
| Tracing/debug | RAM + file JSONL + Langfuse ngoài | `Tracer.events` (`observability.py:100-116,297-359`); `flush()` ghi `runs/<trace_id>.jsonl` (`observability.py:457-468`); Langfuse khi có key (`observability.py:118-149`) | Không | `TRACE_CONTENT=0` mặc định (`observability.py:43-50`); redaction ở `observability.py:221-272`. |
| Online eval / eval report | File JSONL/JSON trong `runs/` | `online_eval.jsonl` (`online_eval.py:65-76`); `runs/eval/rag_eval_*.json` (`rag_eval.py:226-229`) | Không | Telemetry/artifact, không phải dữ liệu nghiệp vụ. |
| Cache câu trả lời | RAM `OrderedDict` | `cache.py:1-4,21,156-161`; mặc định `CACHE_MODE=off` | Không | Không phải source of truth; không nên đưa vào PG. |
| Rate limit state | RAM token bucket | `ratelimit.py:9-37`; mặc định `API_RATE_LIMIT_PER_MIN=0` (`ratelimit.py:19`); key IP-only (`ratelimit.py:40-41`) | Không | Process-local. README đã cảnh báo vấn đề sau reverse proxy/multi-worker. |
| RBAC role bindings | Env JSON `RBAC_ROLE_BINDINGS` | `authorization.py:55-95` (untracked file nhưng hiện diện); `.env.example` bổ sung biến | Không | Chưa có bảng roles; multi-worker cần cùng config. |

### 3.2 Environment defaults liên quan đến persistence

| Biến | Default trong code | Bằng chứng |
|---|---|---|
| `LLM_PROVIDER` | `gemini` | `config.py:44,92` |
| `EMBEDDING_PROVIDER` / `EMBEDDING_DIM` | `hash` / `768` | `config.py:49-51,94,104` |
| `VECTOR_STORE` | `memory` | `config.py:53,105` |
| `SESSION_STORE` | `memory` trong `Settings`; Compose override `postgres` | `config.py:54,106`; `docker-compose.yml:32`; `deploy/docker-compose.prod.yml:30` |
| `STUDENT_SOURCE` | `json` | `config.py:59,111`; `docker-compose.yml:33` |
| `DATABASE_URL` | `postgresql://postgres:postgres@localhost:5432/agentic_rag` | `config.py:55,107` |
| `STUDENTS_DATABASE_URL` | `None` → fallback `DATABASE_URL` | `config.py:60,112`; `students.py:52` |
| `INDEX_DIR` / `DOCS_DIR` / `STUDENTS_PATH` / `TRACE_DIR` | `.index` / `data/docs` / `data/students.json` / `runs` | `config.py:56-61,108-113` |
| `ENABLE_WRITE_TOOLS` | `false` | `config.py:86,134` |
| `TRACE_CONTENT` | `0` | `observability.py:43-45` |
| `CACHE_MODE` | `off` | `cache.py:4,156` |
| `ONLINE_EVAL_RATE` | `0` | `online_eval.py:10,55` |
| `API_RATE_LIMIT_PER_MIN` | `0` (tắt) | `ratelimit.py:19` |

Kết luận: **mặc định runtime vẫn là JSON/file + memory**, không phải PostgreSQL-centric. PostgreSQL chỉ trở thành nguồn dữ liệu khi bật từng flag tương ứng.

---

## 4. Database và migration readiness

### 4.1 Kết nối và khởi tạo schema

- Không có module connection/pool tập trung. Mọi nơi gọi `psycopg.connect()` trực tiếp:
  - `PgStudentRepo.get()`: mở connection ngắn cho mỗi lần đọc (`students.py:29-35`).
  - `PgSessionStore`: mở connection cho `_ensure_table`, `save`, `get` (`agent/memory.py:99-133`).
  - `PgVectorStore`: mở boot connection autocommit để `CREATE EXTENSION`, sau đó giữ **một connection autocommit duy nhất** suốt vòng đời process (`pg_store.py:26-31`).
  - `load_students_to_pg()`: một transaction cho toàn bộ import (`students.py:58-76`).
- Schema được khởi tạo ở ba nơi không đồng bộ:
  1. `db/schema.sql:4-33` — mount vào `/docker-entrypoint-initdb.d` (`docker-compose.yml:14`; `deploy/docker-compose.prod.yml:15`) → chỉ áp dụng khi volume database mới.
  2. `PgSessionStore._ensure_table()` (`agent/memory.py:99-111`).
  3. `PgVectorStore._init_schema()` (`pg_store.py:33-44`).
- Không có `alembic`, script migrate hay bước migrate trong Compose/Dockerfile (quét `alembic|migrate|migration` trong `*.py` không có kết quả; Compose chỉ có db/api/caddy).
- Truy vấn PostgreSQL hiện tại đều dùng parameter `%s` (`students.py:33-38`, `agent/memory.py:117-133`, `pg_store.py:63-92`). Đây là điểm mạnh cần giữ.

### 4.2 Compose/config database

- Dev: image `pgvector/pgvector:pg16`, volume `pgdata`, mount `db/schema.sql`, expose `${DB_PORT:-5432}`, API mount `./data:ro` và `./runs` (`docker-compose.yml:1-49`).
- Prod: DB **không expose port**, Caddy → API, `APP_ENV=production`, `AUTH_MODE=jwt`, `AUTH_SECRET/ISSUER/AUDIENCE` bắt buộc, API vẫn mount `../data:ro` và `../runs` (`deploy/docker-compose.prod.yml:1-64`).
- Cả hai compose đặt `DATABASE_URL` nội bộ và `SESSION_STORE=postgres`, nhưng **không đặt** `VECTOR_STORE=pgvector` và vẫn để `STUDENT_SOURCE` mặc định `json`.

### 4.3 Mức độ sẵn sàng

| Tiêu chí | Trạng thái |
|---|---|
| Có backend PG cho từng domain | Một phần: student/session/vector có; pending, approval, leave request, audit, document metadata thì chưa |
| Nguồn sự thật duy nhất | Chưa — flag mặc định vẫn JSON/memory; cùng một domain có thể có hai nguồn |
| Schema versioned / migration framework | Chưa |
| Backup/restore procedure trong repo | Chưa có script; `UNKNOWN / NEEDS VERIFICATION` xem xét backup hạ tầng bên ngoài |
| Connection pool | Chưa; connection ngắn ở vài nơi, connection dài autocommit ở `PgVectorStore` |
| Transaction cho nghiệp vụ | Một phần (`load_students_to_pg` có transaction; ingest PG tách nhiều transaction do autocommit) |
| Ownership/RLS ở tầng lưu trữ | Chưa; hiện enforce ở tool/API layer |
| Audit log bền vững | Chưa |
| Test DB isolation | Có cơ chế `PG_TEST_DSN`, nhưng fixture dùng `DROP TABLE ... CASCADE`; bắt buộc chỉ dùng DB ephemeral |

**Đánh giá**: repo đủ nền tảng để bắt đầu milestone migration đầu tiên (Alembic baseline + migrate service + backup), nhưng **chưa sẵn sàng cutover** sang PostgreSQL-centric. Không nên bật đồng loạt `STUDENT_SOURCE=postgres`, `VECTOR_STORE=pgvector`, write tools trên dữ liệu thật khi chưa có gate kiểm tra từng domain.

---

## 5. Test baseline và flaky tests

### 5.1 Baseline đã xác nhận

Lệnh chạy lại trong audit (không dùng DB thật):

```powershell
$env:PG_TEST_DSN=""
$env:LLM_PROVIDER="mock"; $env:EMBEDDING_PROVIDER="hash"
$env:VECTOR_STORE="memory"; $env:SESSION_STORE="memory"
$env:STUDENT_SOURCE="json"; $env:API_WRITE_TOOLS="0"
$env:CACHE_MODE="off"; $env:ONLINE_EVAL_RATE="0"; $env:TRACE_CONTENT="0"
$env:AUTH_MODE="jwt"; $env:APP_ENV="test"
& .\.venv\Scripts\python.exe -m pytest -q -rs
```

Kết quả: **185 passed, 11 skipped, 2 warnings in 37.23s** — khớp baseline sau M0.1.

### 5.2 Danh sách skip

| Số | Test | Lý do |
|---|---|---|
| 1 | `tests/test_adapters.py:18` | `anthropic` chưa cài (`pytest.importorskip`) |
| 2 | `tests/test_pgvector.py:24` | `PG_TEST_DSN` trống |
| 3 | `tests/test_pgvector.py:29` | `PG_TEST_DSN` trống |
| 4 | `tests/test_sessions.py:74` | `PG_TEST_DSN` trống |
| 5-10 | `tests/test_students_db.py:39,45,55,59,69,91,134` | `PG_TEST_DSN` trống (7 test dùng fixture `pg`) |
| 11 | `tests/test_students_db.py:134` nằm trong nhóm trên | Đã tính trong 7 test student DB |

Tóm lại: **9 skip do PostgreSQL integration bị tắt**, **1 skip do thiếu optional adapter `anthropic`**; tổng 11. Không có skip nào do lỗi F-23 hay rate limiter.

### 5.3 Test có SQL phá huỷ — chỉ chạy trên DB ephemeral

| File/line | Câu lệnh | Phạm vi |
|---|---|---|
| `tests/test_students_db.py:34` | `DROP TABLE IF EXISTS leave_history, students CASCADE` | fixture `pg` |
| `tests/test_students_db.py:50,75` | `UPDATE students ...` | fixture `pg` |
| `tests/test_students_db.py:113` | `DELETE FROM leave_history; DELETE FROM students;` | fixture `pg` |
| `tests/test_pgvector.py:18` | `DROP TABLE IF EXISTS rag_chunks, rag_parents, rag_meta CASCADE` | fixture `pg_pipeline` |
| `tests/test_sessions.py:69` | `DROP TABLE IF EXISTS chat_sessions CASCADE` | fixture `pg_store` |

Audit đã **không** chạy các test này. Khi chạy sau này, `PG_TEST_DSN` phải trỏ tới database test chuyên dụng, có thể DROP/CREATE, không phải shared/production.

### 5.4 Flaky timing test đã biết

Test: `tests/test_m0_foundation.py::test_stream_timeout_after_provider_chunk_charges_partial_usage`.

- Test tạo `Budget(..., timeout_s=0.001)` (`tests/test_m0_foundation.py:165`) rồi kỳ vọng `TimeoutError` từ stream (`traced.py:129-130`).
- `Budget.__init__` tính `deadline = time.monotonic() + timeout_s` ngay lúc tạo (`agent/guardrails.py:15-19`).
- `TracedLLM.chat_stream()` kiểm tra `budget.llm_exhausted()` **trước khi trả generator** (`llm/traced.py:115-118`). Nếu elapsed time vượt 1 ms giữa lúc tạo budget và preflight, `llm_exhausted()` trả `"quá thời gian"` (`agent/guardrails.py:39-47`) → raise `RuntimeError("LLM budget exhausted")` thay vì `TimeoutError`.
- Quan sát: failure xuất hiện một lần trong full run sau M0.1; chạy riêng test then full run lại đều pass. Đây là flake timing có sẵn, **ngoài phạm vi M0.2**, không được sửa trong audit này.
- Warnings: 2 DeprecationWarning từ Langfuse `set_trace_io()` tại `observability.py:451`, phát sinh trong `tests/test_fast_steps.py::test_direct_step_searches_with_the_goal_and_registers_evidence`. Có sẵn, không ảnh hưởng kết quả.

### 5.5 Liên quan M0.1

Test rate-limit không còn flaky: `tests/test_api_extras.py:24-28` inject fake clock (`RateLimiter(60, burst=2, clock=lambda: t[0])`) thay vì phụ thuộc elapsed time thật của `/chat`. Policy 1 token/s, burst 2, IP-only identity và `Retry-After >= 1` không bị thay đổi.

---

## 6. Risks và thứ tự triển khai đề xuất

### 6.1 Risks

| Priority | Risk | Bằng chứng / hệ quả |
|---|---|---|
| P0 | Pending actions và approval state chỉ ở RAM | `confirmations.py:27-58`, `app.py:64`; restart/multi-worker mất trạng thái, không có audit result |
| P0 | Đơn bảo lưu đã xác nhận chỉ ghi JSONL | `tools/builtin.py:153-159`; không có DB record/idempotency/history |
| P0 | Runtime tự DDL, không có migration framework/backup | `db/schema.sql`, `agent/memory.py:99-111`, `pg_store.py:26-44`; schema drift và khó rollback |
| P1 | Mặc định vẫn JSON/memory, dễ "hai nguồn sự thật" | `config.py:53-61,105-113`; Compose chỉ override session |
| P1 | Connection autocommit dùng chung cho mọi request | `pg_store.py:29`; concurrency/transaction risk |
| P1 | Ingest PG xoá rồi thêm ở hai transaction | `pipeline.py:64-65` + `pg_store.py:71-73`; failure có thể làm mất index của doc |
| P1 | Không có ownership/RLS ở tầng store | Tool layer check `ctx.user_id` (`builtin.py:131-142`), nhưng `PgStudentRepo.get()` nhận id trực tiếp (`students.py:29-38`) |
| P1 | Module trùng `tools/traced.py` với import sai | Untracked, `from .fallback` không resolve; dễ gây nhầm lẫn khi refactor |
| P2 | Rate limit/session/cache process-local | `ratelimit.py`, `agent/memory.py`, `cache.py`; multi-worker không nhất quán |
| P2 | Auth modules quan trọng đang untracked | `auth.py`, `authorization.py` bị bỏ sót khi commit tracked changes → API gãy |
| P3 | Flaky budget timeout test | `tests/test_m0_foundation.py:154-169`; gây noise CI, không liên quan migration |

### 6.2 Thứ tự đề xuất (chỉ design, chưa thực hiện)

1. **M0 – Reconcile working tree**: người dùng xác nhận ý định của `tools/traced.py`, các file patch/notes và auth modules; bảo toàn mọi untracked file until decided.Không xoá khi chưa có quyết định.
2. **M1 – Alembic baseline + migrate service + backup**: version hoá schema hiện có, thêm bước migrate trong Compose, backup/verify trước upgrade; bỏ dần DDL khỏi runtime.
3. **M2 – Students source & idempotent import**: `STUDENT_SOURCE=postgres` theo từng môi trường; importer upsert có đối chiếu count/checksum; read-only DSN cho agent.
4. **M3 – Session ownership + turn append/version**: thay full-jsonb overwrite bằng kiểm tra ownership và concurrency control; connection pool.
5. **M4 – Pending/approval/leave request + audit log**: chuyển RAM state sang bảng, atomic take/execute, ghi actor/result/idempotency trong cùng transaction.
6. **M5 – Documents/versions/ACL + transactional ingest**: metadata/checksum/status/owner trong PG; file gốc stay on disk/object storage; ingest rollback được.
7. **M6 – RLS/least privilege + multi-worker E2E + restore drill**: chỉ cutover từng domain sau gate riêng; giữ fallback config-only một release.

Không bật tất cả flag cùng lúc; mỗi milestone cần gate và rollback path riêng.

---

## 7. Unknowns / cần verification

1. Ý định của `src/agentic_rag/tools/traced.py`: rename có chủ đích, bản nháp, hay copy nhầm? Không có commit history; cần owner xác nhận.
2. Trạng thái thực tế của database hiện có (nếu có): DSN, schema version, row counts, dữ liệu thật, owner; không đọc `.env` thật và không kết nối DB trong audit này.
3. Có hay không tài liệu PDF/DOCX ngoài `data/docs/*.md|*.txt`; hiện code chỉ ingest markdown/text. Cần xác nhận yêu cầu sản phẩm và nơi lưu file gốc.
4. Có historical `runs/leave_requests.jsonl` cần migrate sang PG không; audit không đọc nội dung file dữ liệu.
5. Langfuse có thực sự được cấu hình trong môi trường thật không; chỉ kiểm tra code path và mặc định `TRACE_CONTENT=0`, không đọc key.
6. Mô hình triển khai production là single-worker hay multi-worker; quyết định này ảnh hưởng rate limit, session, pending actions và connection pool.
7. Policy danh tính sau reverse proxy: code/test hiện **cố ý IP-only** và bỏ qua `X-Forwarded-For`; README cảnh báo rủi ro. Cần quyết định trusted-proxy design trước khi đổi, không tự ý đổi trong migration.
8. Nguồn phát hành JWT/IdP và nguồn role bindings production; hiện repo chỉ verify token và đọc env RBAC.
9. Schema drift giữa `db/schema.sql`, runtime DDL và database thật; cần so sánh `information_schema` trên staging trước khi viết migration revision.
10. Phạm vi dữ liệu dùng trong integration test: cần cấp một database ephemeral riêng cho các test có `DROP TABLE ... CASCADE`; không chạy trên DB shared.

---

## 8. Kết luận audit

Repository đang ở trạng thái **có thể chạy baseline ổn định** (`185 passed, 11 skipped`) nhưng **chưa phải PostgreSQL-centric**. Điểm mạnh là đã có các adapter PG và SQL parameterised; điểm chặn là pending/approval, leave request, audit, document metadata và configuration mặc định vẫn nằm ở RAM/file. M0.2 không thay đổi implementation; mọi thay đổi tiếp theo cần đi theo milestone có migration, backup và gate riêng.

File audit này là deliverable duy nhất của M0.2. Không có source code, schema, Docker, env hay dữ liệu database nào bị thay đổi bởi task này.
