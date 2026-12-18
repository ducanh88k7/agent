# Audit & Design: PostgreSQL-Centric Data Architecture cho CampusOps AI

- **Trạng thái**: Audit & design only. Chưa triển khai thay đổi code/schema/cấu hình.
- **Ngày**: 2026-12-17.
- **Phạm vi**: toàn bộ repository `C:\Users\Admin\PycharmProjects\agentic-rag`, truy vết từ API/CLI → service → repository/store → persistence.
- **Phương án mục tiêu (đã quyết định)**: Phương án A — mọi dữ liệu nghiệp vụ là PostgreSQL. File PDF/DOCX gốc stays on disk/object storage; PostgreSQL chỉ lưu metadata, path/object key, checksum, trạng thái, quyền truy cập.
- **Quy ước**: Không đọc/in nội dung `.env` thật; không chạy lệnh phá dữ liệu; không chạy migration/test có `DROP/TRUNCATE` trên DB thật. Các kết luận đều dựa trên implementation đã đọc; trường hợp không đủ bằng chứng ghi rõ `UNKNOWN / NEEDS VERIFICATION`.

---

## 1. Executive summary

Repository đã có ba "hạt nhân" PostgreSQL (`PgStudentRepo`, `PgSessionStore`, `PgVectorStore`) nhưng **chưa phải là kiến trúc PostgreSQL-centric**:

1. **Dữ liệu nghiệp vụ quan trọng nhất vẫn nằm ngoài PostgreSQL**: pending actions/approval state nằm trong `dict` của process (`confirmations.py:27-58`, `app.py:64`); đơn bảo lưu sau xác nhận được ghi append vào `runs/leave_requests.jsonl` (`tools/builtin.py:153-159`). Restart làm mất pending actions; multi-worker không dùng chung trạng thái; không có approval history, result hay idempotency key bền vững.
2. **Cấu hình mặc định vẫn là JSON + memory**: `VECTOR_STORE=memory` (`config.py:53,105`), `STUDENT_SOURCE=json` (`config.py:59,111`), `SESSION_STORE=memory` trong `Settings` (`config.py:54,106`). Docker Compose chỉ override `SESSION_STORE=postgres`; `STUDENT_SOURCE` mặc định `json`; prod compose không set `VECTOR_STORE` (`docker-compose.yml:30-40`, `deploy/docker-compose.prod.yml:28-38`). Do đó deployment mặc định vẫn đọc/ghi `.index/` và `data/students.json`.
3. **Không có migration framework**: schema được tạo rời rạc bằng `db/schema.sql` (chỉ chạy khi volume mới), `PgSessionStore._ensure_table()` (`agent/memory.py:99-111`), `PgVectorStore._init_schema()` + `CREATE EXTENSION` runtime (`retrieval/pg_store.py:26-44`). Không có version, không có status check, không có backup/restore procedure.
4. **Concurrency chưa an toàn**: `PgVectorStore` dùng **một connection autocommit duy nhất** cho mọi request (`pg_store.py:29`), trong khi `/chat` là sync endpoint chạy trong threadpool; session save là last-write-wins toàn bộ mảng `turns` (`agent/memory.py:117-123`); ingest xoá chunk rồi insert ở hai transaction riêng (`pg_store.py:71-73` + `pipeline.py:64-65`).
5. **Authorization chưa được enforce ở tầng lưu trữ**: RAG retrieval không có ACL/tenant predicate; tool search chỉ nhận `year`/`doc_type` do LLM truyền (`tools/builtin.py:22-23`); student repo không có điều kiện ownership (`students.py:29-47`) — hiện an toàn nhờ tool layer (`tools/builtin.py:131-142`), nhưng không phải DB guarantee.
6. **Điểm sáng**: JWT/RBAC fail-closed (`auth.py:102-146`, `authorization.py:98-110`), parameterized SQL ở mọi truy vấn PostgreSQL hiện có, trace mặc định redaction/`TRACE_CONTENT=0` (`observability.py:43-50,221-272`). Đây là nền tốt để xây tiếp.

**P0 (phải xử lý trước khi scale_multi-worker)**: F-01, F-02, F-03, F-05, F-23 (xem Risk register §13).
**P1 (chặn chuyển đổi)**: F-04, F-06, F-07, F-08, F-09, F-10, F-11, F-12, F-13, F-21.

---

## 2. Current architecture

### 2.1 Cấu hình và khởi tạo

| Thành phần | Implementation | Hệ quả |
|---|---|---|
| `Settings.from_env()` | `config.py:90-137`, `load_dotenv()` tại `config.py:7-12` | Mọi backend chọn bằng env; giá trị mặc định vẫn là `json`/`memory`. |
| `build_app()` | `factory.py:12-16` | Pipeline, LLM, tool registry được tạo **một lần** tại module import trong `app.py:61-64` (`_sessions`, `_pending`, `_engine` lazy). |
| `PgSessionStore` | `agent/memory.py:90-150` | Tự tạo bảng `chat_sessions` lúc khởi tạo (`auto_init=True`). |
| `PgVectorStore` | `retrieval/pg_store.py:20-118` | Tự `CREATE EXTENSION`, tự tạo 3 bảng + index. Connection tồn tại suốt đời process. |
| `db/schema.sql` | 33 dòng, `CREATE TABLE IF NOT EXISTS` | Chỉ được mount vào `/docker-entrypoint-initdb.d` (`docker-compose.yml:14`, prod `:15`) → **chỉ áp dụng cho volume mới**. |

### 2.2 Deployment

- Dev compose: `pgvector/pgvector:pg16`, volume `pgdata`, healthcheck `pg_isready`, expose `5432`, API mount `./data:ro` và `./runs` (`docker-compose.yml:1-49`).
- Prod compose: DB không expose, Caddy → api, `APP_ENV=production`, `AUTH_MODE=jwt`, CORS từ `DOMAIN` (`deploy/docker-compose.prod.yml:1-64`).
- Dockerfile: Python 3.10-slim, `pip install -r requirements.txt`, `pip install -e .`, uvicorn 1 worker mặc định (`Dockerfile:2-35`). Không có bước migrate.
- CI: unit tests `python -m pytest -q`; integration job chỉ chạy `tests/test_students_db.py` với `PG_TEST_DSN` tới Postgres ephemeral (`.github/workflows/ci.yml:25-53`).

---

## 3. Persistence inventory

| Data domain | Current storage | Current implementation | PostgreSQL target | Required changes | Risk |
|---|---|---|---|---|---|
| Hồ sơ sinh viên | `data/students.json` **hoặc** PG (`students`) | `JsonStudentRepo` / `PgStudentRepo`, chọn bởi `make_student_repo()` (`students.py:14-55`) | `students` (mở rộng `tenant_id`, timestamp, `version`, `deleted_at`) | Set `STUDENT_SOURCE=postgres`, dừng đọc JSON ở runtime; giữ JSON làm seed import | P1 (F-08) |
| Lịch sử bảo lưu | JSON `leave_history[]` **hoặc** `leave_history` | `PgStudentRepo.get()` đọc `leave_history`; `load_students_to_pg()` delete+insert (`students.py:38,73-75`) | `leave_history` + FK, `UNIQUE(student_id, semester)` | Import idempotent có kiểm tra số lượng; không xoá row ngoài JSON而无 explicit prune | P1 (F-10) |
| Đơn bảo lưu đã xác nhận | **`runs/leave_requests.jsonl`** | `submit_leave_request` append record, ID `LR-{int(time.time())}` (`tools/builtin.py:153-159`) | `leave_requests` + `approval_events` | Thay file append bằng INSERT trong transaction; ID dùng uuid/sequence | **P0 (F-02)** |
| Chat sessions & history | RAM **`chat_sessions.turns` jsonb** tuỳ `SESSION_STORE` | `SessionStore._s` (`memory.py:77`) / `PgSessionStore.save` upsert toàn bộ `turns` (`memory.py:113-150`) | `chat_sessions` + `chat_turns` (append-only) | Normalize turns, row lock/optimistic version, ownership constraint | P1 (F-06) |
| Pending actions | **Process-local `dict`** | `PendingActions._items` + `threading.Lock` (`confirmations.py:27-58`), module-level `_pending` (`app.py:64`) | `pending_actions` | Chuyển create/list/take sang SQL atomic transition; TTL bằng DB timestamp | **P0 (F-01)** |
| Approval state/history | **Không tồn tại** | `/confirm` gọi `take()` rồi execute, không ghi result (`app.py:209-228`) | `approval_events`, `audit_logs`, `tool_executions` | Ghi actor, thời điểm, kết quả, idempotency key | P1 (F-07) |
| RAG document metadata | Front-matter trong chunk/parent JSONB; `.index/meta.json` | `chunking.py:41-50,131-145`, `stores.py:126-151`, `pg_store.py:35,113-118` | `documents`, `document_versions`, `rag_meta`, `rag_index_state` | Thêm checksum, source_uri, status, owner, visibility, version | P1 (F-21) |
| RAG parents/chunks/embeddings | `.index/*.json,npy` **hoặc** `rag_parents`/`rag_chunks` | `MemoryStore` (`stores.py:59-151`) / `PgVectorStore` (`pg_store.py:33-69`) | PG + `embedding_profiles`, partial HNSW | Xoá runtime DDL; transaction ingest; pool | P1 (F-03, F-04, F-11) |
| RAG index state/fingerprint | `.index/meta.json` / `rag_meta['index']` | `pipeline.py:53-58,73`, `pg_store.py:113-118` | `rag_index_state` theo `(profile_id, document_version_id)` | Fingerprint gồm provider/model/dim/config hash | P1 (F-11) |
| Audit log nghiệp vụ | **Không có** | — | `audit_logs` append-only + hash chain | Định nghĩa event taxonomy, retention, quyền INSERT-only | P1 (F-07) |
| Tool execution history | Trace JSONL (telemetry) | `observability.py:297-359` ghi event `tool` | `tool_executions` cho side-effect; trace giữ observability | Tách business result khỏi debug trace | P2 (F-17) |
| RBAC bindings | Env JSON `RBAC_ROLE_BINDINGS` | `authorization.py:55-95` | Giữ env cho phase 1; DB-backed roles là phase sau | Đảm bảo mọi worker cùng config | P2 (F-18) |
| Rate limit | RAM token bucket | `ratelimit.py:9-37` | Không bắt buộc đưa vào PG (không phải business data) | Nếu cần chính xác multi-worker → Redis/PG riêng | P2 (F-16) |
| Answer cache | RAM `OrderedDict` | `cache.py:62-148` | Giữ RAM (cache, không phải source of truth) | Không đưa vào PG; lưu ý fingerprint cache per-worker | P2 (F-16) |
| Trace/debug logs | `runs/<trace_id>.jsonl`, Langfuse | `observability.py:457-487` | **Không đưa vào PG** (telemetry) | Giữ observability riêng | P2 (F-17) |
| Online eval scores | `runs/online_eval.jsonl` + Langfuse | `online_eval.py:67-85` | Giữ telemetry | — | P3 |
| Evaluation datasets/reports | `data/eval/*.jsonl`, `runs/eval/*.json` | `evaluation.py`, `rag_eval.py:226-229`, `eval_report.py:55-60` | Giữ file/artifact store | Không phải dữ liệu nghiệp vụ | P3 |
| File PDF/DOCX gốc | **Không tìm thấy code ingest PDF/DOCX**; chỉ `.md/.txt` trong `data/docs` | `cli.py:84-88`, `pipeline.py:68-76` | Disk/object storage + metadata trong PG | `UNKNOWN / NEEDS VERIFICATION`: cần xác nhận có tài liệu nhạy sản phẩm không | P1/F-21 |
| DB bootstrap | `db/schema.sql` + runtime DDL | `schema.sql:4-33`, `memory.py:103-111`, `pg_store.py:26-44` | Alembic migrations | Bỏ DDL khỏi runtime | P1 (F-09) |

---

## 4. Data flow analysis

### 4.1 `POST /chat` (`app.py:140-155`)

1. `current_principal` → JWT (`auth.py:149-177`) → `principal_with_roles` (`authorization.py:88-95`); permission `CHAT_USE`.
2. `_sessions.get(req.session_id, user_id)` → `PgSessionStore.get()` nếu `SESSION_STORE=postgres` (`memory.py:125-150`),否则 RAM. **App kiểm tra `session.user_id != user_id` → 403** (`app.py:148-150`), nhưng storage đã đọc row trước khi kiểm tra (F-06).
3. `engine().ask(...)` (`orchestrator.py:83-152`): tạo `Tracer`, `Budget`, `EvidenceStore`, `ToolContext` mang `user_id` từ Principal; router → direct/rag/agent/plan.
4. Tool `get_student_record` (`builtin.py:129-148`) gọi `repo.get(ctx.user_id)` → JSON hoặc `PgStudentRepo` (`students.py:29-47`). **Không có tham số student_id từ LLM**; tham số lạ bị loại (`tools/base.py:72-88`).
5. Tool `search_documents` (`builtin.py:20-46`) → `pipeline.retrieve(query, {year, doc_type})` → store PG hoặc memory. **Không có principal/ACL truyền vào retrieval** (F-05).
6. Tool ghi (khi `API_WRITE_TOOLS=1`) gọi `confirm` → `PendingActions.create()` trong RAM (`confirmations.py:61-69`); response kèm `pending_actions` từ RAM (`app.py:153-154`).
7. `session.add_turn()` → callback `PgSessionStore.save()` **ghi đè toàn bộ `turns`** (`memory.py:66-70,117-123`).
8. `Tracer.flush()` ghi `runs/<trace_id>.jsonl` (`observability.py:457-468`).

### 4.2 `POST /chat/stream` (`app.py:161-196`)

Giống `/chat`; pending actions được chèn vào event `done` (`app.py:184-185`). Generator chạy sau khi response trả về; session/turn vẫn lưu theo callback.

### 4.3 `GET /pending` / `POST /confirm` (`app.py:202-228`)

- `/pending`: filter RAM theo `principal.user_id` (`confirmations.py:45-48`).
- `/confirm`: `_pending.take(action_id, user_id)` — **xoá khỏi dict trước khi thực thi** (`confirmations.py:50-58`); nếu `approve=True`, tạo `ToolContext` mới với `confirm=lambda *_: True` và execute tool (`app.py:224-227`); tool ghi append vào JSONL. **Không có ghi trạng thái "executed/failed" tại DB, không có result, không có reboot recovery.**

### 4.4 `cli ingest` (`cli.py:84-88`)

`build_pipeline` (`retrieval/__init__.py:6-18`) → `MemoryStore.load()` hoặc `PgVectorStore`. `ingest_dir` (`pipeline.py:68-76`): với mỗi file `.md/.txt`, `doc_id = f.stem`, `delete_doc(doc_id)` rồi `add(...)`, sau đó `set_meta(fingerprint)` và `save()` (chỉ MemoryStore ghi đĩa). **Với pgvector, `delete_doc` và `add` nằm ở 2 transaction riêng vì connection `autocommit=True`** (F-04).

### 4.5 `cli load-students` (`cli.py:73-77`)

`load_students_to_pg()` (`students.py:58-76`): đọc JSON → mở một transaction → chạy toàn bộ `db/schema.sql` → upsert `students` → `DELETE leave_history` per student → insert lại. Idempotent với dữ liệu **có trong JSON**, không prune student đã xoá khỏi JSON; không kiểm tra số bản ghi (F-10).

### 4.6 Trace/telemetry

`Tracer.event()` (`observability.py:297-359`) gửi span Langfuse (nếu có key) và giữ event trong RAM; `flush()` ghi JSONL với redact lần cuối. `online_eval` ghi riêng `online_eval.jsonl`. Đây là telemetry, không phải audit nghiệp vụ.

---

## 5. Target PostgreSQL architecture

### Nguyên tắc

1. **PostgreSQL là nguồn sự thật duy nhất** cho mọi domain trong bảng §3 (trừ telemetry/cache/file gốc).
2. Mọi ghi nghiệp vụ đi qua repository/service có transaction rõ ràng; **không DDL trong runtime**.
3. Mọi truy vấn có tenant/ownership predicate ở tầng store (RLS + explicit predicate), không chỉ ở tool/UI.
4. Side-effect có idempotency key + atomic state transition; audit event được ghi trong cùng transaction với thay đổi trạng thái.
5. File gốc (PDF/DOCX) ở disk/object storage; PG lưu `source_uri`, `checksum_sha256`, `status`, `visibility`, `owner`, `document_versions`.

### Thành phần target

| Layer | Trách nhiệm | Gợi ý module |
|---|---|---|
| Migration | Alembic revisions, baseline/adopt/upgrade, status | `db/migrations/`, `alembic.ini` |
| Connection | Pool, read-only pool, statement_timeout, retry 40001/40P01 | `agentic_rag/db.py` (mới) |
| Repositories | `PgStudentRepository`, `PgSessionRepository`, `PgPendingRepository`, `PgDocumentRepository`, `PgVectorStore` cập nhật | `students.py`, `agent/memory.py`, `confirmations.py`, `retrieval/pg_store.py` |
| Service | `ApprovalService`, `DocumentIngestService`, `AuditService` | `services/` (mới) |
| Observability | Langfuse + JSONL giữ nguyên; business audit tách riêng | `observability.py`, `audit_logs` |

---

## 6. ERD Mermaid

```mermaid
erDiagram
    STUDENTS ||--o{ LEAVE_HISTORY : "has semesters"
    STUDENTS ||--o{ LEAVE_REQUESTS : "submits"
    CHAT_SESSIONS ||--o{ CHAT_TURNS : "contains"
    CHAT_SESSIONS ||--o{ PENDING_ACTIONS : "originates"
    PENDING_ACTIONS ||--o| LEAVE_REQUESTS : "produces after approval"
    PENDING_ACTIONS ||--o{ APPROVAL_EVENTS : "records transitions"
    PENDING_ACTIONS ||--o{ TOOL_EXECUTIONS : "idempotently executes"
    DOCUMENTS ||--o{ DOCUMENT_VERSIONS : "has versions"
    DOCUMENT_VERSIONS ||--o{ RAG_PARENTS : "generates"
    RAG_PARENTS ||--o{ RAG_CHUNKS : "contains children"
    EMBEDDING_PROFILES ||--o{ RAG_CHUNKS : "defines vector space"
    DOCUMENT_VERSIONS ||--o{ RAG_INDEX_STATE : "indexed as"
    STUDENTS ||--o{ AUDIT_LOGS : "subject of"
    CHAT_SESSIONS ||--o{ AUDIT_LOGS : "session context"

    STUDENTS {
        text student_id PK
        text tenant_id
        text name
        text major
        numeric gpa_semester
        integer conduct_score
        text discipline
        integer failed_courses
        integer credits_registered
        text current_semester
        bigint version
        timestamptz created_at
        timestamptz updated_at
        timestamptz deleted_at
    }
    LEAVE_HISTORY {
        bigserial id PK
        text student_id FK
        text semester
        text reason
    }
    LEAVE_REQUESTS {
        text id PK
        text student_id FK
        text action_id FK
        text semester
        text reason
        text status
        text created_by
        text decided_by
    }
    CHAT_SESSIONS {
        text session_id PK
        text tenant_id
        text user_id
        text summary
        bigint version
        timestamptz expires_at
        timestamptz updated_at
    }
    CHAT_TURNS {
        bigint seq PK
        text session_id FK
        text role
        text content
        jsonb metadata
    }
    PENDING_ACTIONS {
        text id PK
        text requester_user_id
        text session_id FK
        text tool_name
        jsonb args
        text idempotency_key
        text status
        text locked_by
        timestamptz expires_at
        bigint version
    }
    APPROVAL_EVENTS {
        bigserial id PK
        text action_id FK
        text event_type
        text actor_user_id
        timestamptz occurred_at
        jsonb details
    }
    TOOL_EXECUTIONS {
        text idempotency_key PK
        text action_id FK
        text tool_name
        text status
        jsonb result
    }
    DOCUMENTS {
        text id PK
        text source_uri
        text checksum_sha256
        text mime_type
        text status
        text owner_user_id
        text visibility
        jsonb metadata
    }
    DOCUMENT_VERSIONS {
        bigserial id PK
        text document_id FK
        integer version_no
        text checksum_sha256
        text parser_version
        text embedding_profile_id FK
    }
    RAG_PARENTS {
        text id PK
        text document_id FK
        text document_version_id FK
        text title
        text text
        jsonb metadata
    }
    RAG_CHUNKS {
        text id PK
        text parent_id FK
        text document_id FK
        text document_version_id FK
        text embedding_profile_id FK
        text body
        text text
        tsvector tsv
        jsonb metadata
        vector embedding
    }
    EMBEDDING_PROFILES {
        text id PK
        text provider
        text model
        integer dim
        jsonb fingerprint
        boolean is_active
    }
    RAG_INDEX_STATE {
        text profile_id FK
        bigint document_version_id FK
        text status
        integer chunk_count
        timestamptz last_ingested_at
    }
    AUDIT_LOGS {
        bigserial id PK
        text tenant_id
        text actor_user_id
        text action
        text resource_type
        text resource_id
        text outcome
        jsonb details
        text hash_chain
    }
```

---

## 7. Schema design

> Ký hiệu: `tenant_id text NOT NULL DEFAULT 'campusops'` được thêm vào mọi bảng nghiệp vụ; RLS bật theo `current_setting('app.tenant_id', true)`. `vector({dim})` là placeholder — số chiều do **embedding profile** quyết định và được tạo bởi migration, không phải runtime. Mọi timestamp là `timestamptz`. Soft delete bằng `deleted_at`.

### 7.1 Students / leave history (mở rộng bảng hiện có)

```sql
ALTER TABLE students
  ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'campusops',
  ADD COLUMN IF NOT EXISTS version bigint NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN IF NOT EXISTS updated_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN IF NOT EXISTS deleted_at timestamptz,
  ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'import';

ALTER TABLE students ADD CONSTRAINT students_discipline_ck
  CHECK (discipline IN ('không','khiển trách','cảnh cáo','đình chỉ'));
CREATE INDEX IF NOT EXISTS students_tenant_active ON students (tenant_id) WHERE deleted_at IS NULL;

-- leave_history giữ nguyên unique(student_id, semester), bổ sung audit/traceability
ALTER TABLE leave_history
  ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'campusops',
  ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN IF NOT EXISTS created_by text;
```

`total_leave_semesters` **luôn được tính bằng `count(*)`**, không lưu cột dễ lệch (đúng thiết kế hiện tại tại `students.py:46`).

### 7.2 Chat sessions / conversation history

```sql
ALTER TABLE chat_sessions
  ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'campusops',
  ADD COLUMN IF NOT EXISTS summary text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS version bigint NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS expires_at timestamptz,
  ADD COLUMN IF NOT EXISTS deleted_at timestamptz,
  ADD CONSTRAINT chat_sessions_owner_ck CHECK (user_id IS NOT NULL),
  ADD CONSTRAINT chat_sessions_tenant_session_uq UNIQUE (tenant_id, session_id);

-- Thay thế việc overwrite jsonb turns bằng append-only turns
CREATE TABLE chat_turns (
  tenant_id  text NOT NULL DEFAULT 'campusops',
  session_id text NOT NULL,
  seq        bigint NOT NULL,
  role       text NOT NULL CHECK (role IN ('user','assistant','system')),
  content    text NOT NULL,
  metadata   jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, session_id, seq),
  FOREIGN KEY (tenant_id, session_id) REFERENCES chat_sessions (tenant_id, session_id) ON DELETE CASCADE
);
CREATE INDEX chat_turns_session_seq ON chat_turns (tenant_id, session_id, seq);
```

Migration backfill: đọc `chat_sessions.turns` (`[[q,a], ...]`) → insert `chat_turns` với `seq` chẵn/lẻ; giữ cột `turns` làm read-model tạm thời, drop ở release sau.

### 7.3 Pending actions / approvals / tool executions

```sql
CREATE TYPE pending_status AS ENUM
  ('pending','executing','executed','failed','rejected','expired','cancelled');

CREATE TABLE pending_actions (
  id                text PRIMARY KEY,
  tenant_id         text NOT NULL DEFAULT 'campusops',
  requester_user_id text NOT NULL,
  session_id        text NOT NULL,
  tool_name         text NOT NULL,
  args              jsonb NOT NULL DEFAULT '{}'::jsonb,
  idempotency_key   text,
  status            pending_status NOT NULL DEFAULT 'pending',
  version           bigint NOT NULL DEFAULT 1,
  attempts          integer NOT NULL DEFAULT 0,
  locked_by         text,
  locked_at         timestamptz,
  expires_at        timestamptz NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now(),
  decided_at        timestamptz,
  decided_by        text,
  result            jsonb,
  error             text,
  FOREIGN KEY (tenant_id, session_id) REFERENCES chat_sessions (tenant_id, session_id),
  UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX pending_due ON pending_actions (tenant_id, status, expires_at);
CREATE INDEX pending_owner ON pending_actions (tenant_id, requester_user_id, status);

CREATE TABLE approval_events (
  id            bigserial PRIMARY KEY,
  tenant_id     text NOT NULL DEFAULT 'campusops',
  action_id     text NOT NULL REFERENCES pending_actions(id) ON DELETE RESTRICT,
  event_type    text NOT NULL CHECK (event_type IN
    ('created','approved','rejected','execution_started','executed','failed','expired','retried','cancelled')),
  actor_user_id text,
  actor_roles   text[] NOT NULL DEFAULT '{}',
  request_id    text,
  trace_id      text,
  details       jsonb NOT NULL DEFAULT '{}'::jsonb,
  occurred_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX approval_events_action ON approval_events (action_id, occurred_at);

CREATE TABLE tool_executions (
  idempotency_key text PRIMARY KEY,
  tenant_id       text NOT NULL DEFAULT 'campusops',
  action_id       text REFERENCES pending_actions(id),
  tool_name       text NOT NULL,
  status          text NOT NULL CHECK (status IN ('running','succeeded','failed')),
  result          jsonb,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE leave_requests (
  id          text PRIMARY KEY,
  tenant_id   text NOT NULL DEFAULT 'campusops',
  student_id  text NOT NULL REFERENCES students(student_id),
  action_id   text NOT NULL UNIQUE REFERENCES pending_actions(id),
  semester    text NOT NULL,
  reason      text,
  status      text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','submitted','approved','rejected','cancelled')),
  created_by  text NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  decided_by  text,
  decided_at  timestamptz
);
CREATE INDEX leave_requests_student ON leave_requests (tenant_id, student_id, created_at DESC);
```

### 7.4 Documents, versions, embedding profiles

```sql
CREATE TABLE embedding_profiles (
  id           text PRIMARY KEY,       -- vd 'gemini:gemini-embedding-001:768:v1'
  provider     text NOT NULL,
  model        text NOT NULL,
  dim          integer NOT NULL CHECK (dim BETWEEN 1 AND 2000),
  fingerprint  jsonb NOT NULL,         -- provider+model+dim+config hash+parser version
  is_active    boolean NOT NULL DEFAULT false,
  created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE documents (
  id              text PRIMARY KEY,     -- KHÔNG dùng f.stem làm id duy nhất
  tenant_id       text NOT NULL DEFAULT 'campusops',
  title           text,
  source_uri      text NOT NULL,        -- path trên disk hoặc object key; KHÔNG lưu binary
  source_type     text NOT NULL CHECK (source_type IN ('local','s3','gcs')),
  checksum_sha256 text NOT NULL,
  mime_type       text,
  status          text NOT NULL DEFAULT 'discovered'
                    CHECK (status IN ('discovered','parsing','parsed','indexed','failed','archived')),
  owner_user_id   text,
  visibility      text NOT NULL DEFAULT 'restricted' CHECK (visibility IN ('public','restricted')),
  metadata        jsonb NOT NULL DEFAULT '{}'::jsonb,
  version         bigint NOT NULL DEFAULT 1,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  deleted_at      timestamptz,
  UNIQUE (tenant_id, source_uri, checksum_sha256)
);
CREATE INDEX documents_visible ON documents (tenant_id, visibility) WHERE deleted_at IS NULL;

CREATE TABLE document_versions (
  id                 bigserial PRIMARY KEY,
  tenant_id          text NOT NULL DEFAULT 'campusops',
  document_id        text NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  version_no         integer NOT NULL,
  checksum_sha256    text NOT NULL,
  parser_version     text NOT NULL,
  embedding_profile_id text NOT NULL REFERENCES embedding_profiles(id),
  status             text NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending','indexing','indexed','failed','archived')),
  metadata           jsonb NOT NULL DEFAULT '{}'::jsonb,
  indexed_at         timestamptz,
  created_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (document_id, version_no)
);

CREATE TABLE rag_index_state (
  profile_id         text NOT NULL REFERENCES embedding_profiles(id),
  document_version_id bigint NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
  status             text NOT NULL CHECK (status IN ('pending','indexing','indexed','failed','archived')),
  chunk_count        integer NOT NULL DEFAULT 0,
  last_error         text,
  last_ingested_at   timestamptz,
  updated_at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (profile_id, document_version_id)
);
```

### 7.5 RAG parents / chunks (mở rộng bảng hiện có)

```sql
ALTER TABLE rag_parents
  ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'campusops',
  ADD COLUMN IF NOT EXISTS document_version_id bigint REFERENCES document_versions(id),
  ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'restricted',
  ADD COLUMN IF NOT EXISTS deleted_at timestamptz,
  ALTER COLUMN doc_id SET NOT NULL;

ALTER TABLE rag_chunks
  ADD COLUMN IF NOT EXISTS tenant_id text NOT NULL DEFAULT 'campusops',
  ADD COLUMN IF NOT EXISTS document_version_id bigint REFERENCES document_versions(id),
  ADD COLUMN IF NOT EXISTS embedding_profile_id text REFERENCES embedding_profiles(id),
  ADD COLUMN IF NOT EXISTS visibility text NOT NULL DEFAULT 'restricted',
  ADD COLUMN IF NOT EXISTS chunk_index integer,
  ADD COLUMN IF NOT EXISTS deleted_at timestamptz,
  ALTER COLUMN parent_id SET NOT NULL,
  ALTER COLUMN doc_id SET NOT NULL;

CREATE INDEX rag_chunks_acl ON rag_chunks (tenant_id, visibility, doc_id) WHERE deleted_at IS NULL;
CREATE INDEX rag_chunks_meta_gin ON rag_chunks USING gin (metadata jsonb_path_ops);
CREATE INDEX rag_chunks_tsv ON rag_chunks USING gin (tsv);
-- Tạo theo profile, trong migration (partial index):
-- CREATE INDEX rag_chunks_hnsw_<profile> ON rag_chunks USING hnsw (embedding vector_cosine_ops)
--   WHERE deleted_at IS NULL AND embedding_profile_id = '<profile>';
```

**Lưu ý dimension**: không thể thay đổi `vector(dim)` của cột đã có bằng `ALTER COLUMN TYPE` an toàn khi có index. Khi đổi embedding profile, migration tạo bảng/index mới (xem §8.4), backfill, swap view active, giữ bản cũ đến khi nghiệm thu.

### 7.6 Audit logs

```sql
CREATE TABLE audit_logs (
  id             bigserial PRIMARY KEY,
  tenant_id      text NOT NULL DEFAULT 'campusops',
  actor_user_id  text,
  actor_roles    text[] NOT NULL DEFAULT '{}',
  action         text NOT NULL,          -- vd 'pending.confirm', 'document.ingest'
  resource_type  text NOT NULL,
  resource_id    text,
  outcome        text NOT NULL CHECK (outcome IN ('success','failure','denied')),
  request_id     text,
  trace_id       text,
  ip             inet,
  user_agent     text,
  details        jsonb NOT NULL DEFAULT '{}'::jsonb,
  occurred_at    timestamptz NOT NULL DEFAULT now(),
  prev_hash      text,
  hash           text NOT NULL
);
CREATE INDEX audit_occurred ON audit_logs (occurred_at DESC);
CREATE INDEX audit_resource ON audit_logs (tenant_id, resource_type, resource_id);
-- Append-only: thu hồi UPDATE/DELETE khỏi application role; partition theo tháng nếu volume lớn.
```

### 7.7 RLS và transaction boundaries

- Bật `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` cho mọi bảng có `tenant_id`; policy dùng `current_setting('app.tenant_id')`. Với session/pending, policy bổ sung `user_id = current_setting('app.user_id', true)`.
- App role (`campusops_app`) chỉ có `SELECT/INSERT/UPDATE` cần thiết; role reader (`campusops_reader`) chỉ `SELECT` trên bảng cho phép; role auditor chỉ `SELECT` audit_logs. Không dùng superuser `postgres` của compose cho ứng dụng.
- Transaction boundary: (1) mỗi request/operation một transaction; (2) approve+: update pending + insert approval_event + insert leave_request (+ tool_execution) **cùng transaction**; (3) ingest một document version: insert version + parents + chunks + index_state **cùng transaction**, lấy `pg_advisory_xact_lock(hashtext(doc_id))`.

---

## 8. Migration strategy

### 8.1 Đánh giá

**Khuyến nghị: dùng Alembic.** Lý do: Python-native, đã có extras `pg`, hỗ trợ `alembic current/heads/history`, DDL transaction trong PostgreSQL, autogenerate có thể dùng để đối chiếu (không thay thế review tay). Không nên tiếp tục `CREATE TABLE IF NOT EXISTS` trong runtime vì: (a) chỉ tạo mới, không sửa cột/index đã tồn tại; (b) chạy ở mọi worker lúc import; (c) không có version/rollback/audit.

### 8.2 Cấu trúc đề xuất

```
alembic.ini
db/migrations/env.py            # đọc DATABASE_URL từ env, không đọc/in .env
db/migrations/versions/
  0001_adopt_baseline.py        # extension vector + adopt students/leave_history/chat_sessions nếu chưa có
  0002_tenant_audit_columns.py  # tenant_id/version/timestamps + audit_logs
  0003_chat_turns.py            # create chat_turns + backfill từ turns jsonb
  0004_documents_versions.py    # documents/document_versions/embedding_profiles/rag_index_state
  0005_rag_acl_and_profiles.py  # cột ACL/profile trên rag_* + partial HNSW
  0006_pending_approvals.py     # pending_actions/approval_events/tool_executions/leave_requests
  0007_rls_and_privileges.py    # RLS policies, grants, revoke superuser usage
```

Quy ước: mọi revision `upgrade()` **và** `downgrade()` đều được review; expansion → backfill → contraction, không ghép drop column vào revision tạo cột.

### 8.3 Startup order (Docker)

```yaml
services:
  db: ...  # healthcheck pg_isready, volume pgdata
  migrate:
    build: .
    command: ["alembic", "upgrade", "head"]
    depends_on: { db: { condition: service_healthy } }
    env_file: .env
  api:
    depends_on:
      db: { condition: service_healthy }
      migrate: { condition: service_completed_successfully }
```

`db/schema.sql` chỉ giữ lại (hoặc bỏ hẳn) cho fresh bootstrap extension/role; **không còn là nguồn định nghĩa schema cho runtime**. Kiểm tra status bằng `alembic current` trong migrate container và暴露 version qua `/health` (chỉ giá trị version, không secrets).

### 8.4 Import JSON → PostgreSQL

- Script mới `scripts/import_students.py`: `--dsn`, `--file`, `--dry-run`, `--batch-size`, `--expected-count`, `--checksum`, `--prune` (mặc định **tắt**).
- Idempotent: upsert theo `student_id`; `leave_history` upsert theo `(student_id, semester)` thay vì delete+insert toàn bộ (`students.py:73` hiện tại).
- Mỗi batch là một transaction; invalid row vào bảng quarantine, không làm whole import fail.
- Sau import: so sánh `count(students)` với số key JSON, `count(leave_history)` với tổng mảng `leave_history`, và đối chiếu từng `student_id` (`total_leave_semesters`, GPA). Ghi một dòng `audit_logs` cho lần import.
- Không xoá row PG nào khi JSON thiếu, trừ khi `--prune` được truyền kèm backup id.

### 8.5 Backup/restore & failure handling

- Trước mỗi `alembic upgrade`: `pg_dump -Fc` vào volume backup riêng; verify `pg_restore --list`; retention 30 ngày.
- DDL của PostgreSQL nằm trong transaction → revision lỗi sẽ rollback; không chạy `DROP DATABASE/SCHEMA/TRUNCATE`.
- Restore drill trên staging (không production) với DB ephemeral; acceptance: restore → `alembic current` → chạy unit + integration tests → đối chiếu count.
- Nếu migration thất bại giữa chừng: giữ nguyên backup, **không** auto-downgrade trên production; để SRE quyết định sau khi đọc log.

### 8.6 Migration embedding model/dimension

1. Tạo `embedding_profiles` mới với fingerprint khác.
2. Tạo bảng/index vector mới (dimension mới), giữ bảng cũ online.
3. Background re-embed theo `document_versions`; cập nhật `rag_index_state`.
4. Chuyển view active sang profile mới; chạy golden set retrieval; chỉ sau đó archive profile cũ.
5. `RAGPipeline._check_fingerprint()` (`pipeline.py:53-58`) được thay bằng kiểm tra profile active trên DB.

---

## 9. Security analysis

| Khu vực | Hiện trạng (bằng chứng) | Vấn đề | Target | Priority |
|---|---|---|---|---|
| Authentication | JWT HS256, require `exp/iss/aud/sub`, reject `X-User-Id` kèm Bearer (`auth.py:102-177`) | Tốt; không đổi logic | Giữ nguyên; đưa secret vào secret manager, không `.env` plaintext | P2 |
| Authorization HTTP | RBAC env JSON, fail-closed (`authorization.py:55-110`) | Bindings là process-local; worker khác config → lệch quyền | Mọi worker cùng config hoặc DB-backed roles | P2 |
| Student ownership | Tool dùng `ctx.user_id`, không nhận `student_id` (`builtin.py:131-148`) | Repository không có ownership predicate; code khác có DSN đọc được mọi hồ sơ | Reader role + RLS + repository method `get_for_user()` | P1 |
| Document ACL | `search_documents` chỉ filter `year/doc_type` do LLM truyền (`builtin.py:22-23`); `PgVectorStore._where` nhận filter bất kỳ (`pg_store.py:47-58`) | **Không có ACL/tenant**; user có `documents:search` đọc được mọi chunk | `documents.visibility/owner`, `rag_chunks.visibility`, predicate bắt buộc từ Principal, không lấy ACL từ LLM | **P0** |
| Approval ownership | `take()` so `user_id` (`confirmations.py:50-58`), permission `PENDING_CONFIRM_SELF` | State ở RAM; không có `decided_by`, result, history | Row-level `WHERE requester_user_id = :principal`, approval_events append-only | **P0** |
| Audit integrity | Không có audit nghiệp vụ | Không truy vết được ai duyệt/đổi gì | `audit_logs` append-only + hash chain + revoke UPDATE/DELETE | P1 |
| SQL injection | Mọi query PG dùng `%s`; `_where` parameterize key+value (`pg_store.py:47-58`); `tsquery` parameterize (`pg_store.py:89-92`) | Không tìm thấy injection; `to_tsquery` có thể raise syntax error trên token lạ | Giữ parameterized; thêm mapping filter key whitelist | P2 |
| Sensitive logs | Tracer redact user/student/session/secret, `TRACE_CONTENT=0` (`observability.py:43-50,221-272`) | `leave_requests.jsonl` ghi raw `user` + `args` (`builtin.py:158`) | Chuyển sang `leave_requests` table; file log chỉ telemetry | P1 |
| DB credentials | Compose inject `DATABASE_URL` với user/pass; dev default `postgres/postgres` (`docker-compose.yml:7-9,31`) | Superuser app; default yếu; `readonly_role.sql` có placeholder password | Role riêng, least privilege, secret manager, không secret trong docs | P1 |
| File gốc | Không có ingest PDF/DOCX trong code | `UNKNOWN / NEEDS VERIFICATION` về tài liệu nhạy ngoài `data/docs` | Object key + checksum + ACL trong PG | P1 |

---

## 10. Concurrency analysis

| Tình huống | Hành vi hiện tại | Đánh giá | Target |
|---|---|---|---|
| Hai request confirm cùng lúc, **cùng worker** | `threading.Lock` trong `take()` (`confirmations.py:52-58`) → một request lấy được, request kia `None` → 404 | Không double-execute trong cùng process, nhưng **không bền vững**: xoá khỏi dict trước khi execute; crash sau đó = mất dấu vết | `UPDATE ... WHERE status='pending' AND expires_at>now() RETURNING` + `FOR UPDATE`, insert event cùng transaction, lease `executing` có reconciliation |
| Hai request confirm, **khác worker** | Mỗi worker có `_pending` riêng (`app.py:64`); action chỉ tồn tại ở worker tạo ra; worker khác trả 404 | **Không一致性**: user retry có thể gặp worker khác; không có nguồn sự thật chung | Bảng `pending_actions` dùng chung; idempotency key chặn double side-effect |
| Concurrent session updates | Hai request đọc cùng `turns`, mỗi bên `save()` upsert toàn bộ mảng (`memory.py:117-123`) | **Lost update**; summary compression (`summarizer.py:42` → `apply_summary`) cũng overwrite | `chat_turns` append-only + `seq` PK; `UPDATE chat_sessions ... WHERE version = :expected RETURNING`; retry 40001 |
| `PgVectorStore` multi-thread | Một connection autocommit dùng chung (`pg_store.py:29`) trong khi FastAPI sync endpoints chạy threadpool | **P0**: connection psycopg không thread-safe; transaction của request này có thể lẫn request khác | `psycopg_pool.ConnectionPool`, mỗi operation `with pool.connection()`, `autocommit=False` |
| Ingest/delete document | `delete_doc` (2 DELETE autocommit) rồi `add()` (`transaction()`) (`pg_store.py:61-73`, `pipeline.py:64-65`) | Xoá thành công + insert fail = tài liệu biến mất khỏi index, file vẫn còn | Một transaction + advisory lock per `doc_id`; soft delete active version; backfill trước khi archive |
| Multiple API workers | RAM store: sessions(memory), pending, cache, rate limit, `PgVectorStore.conn` | Mỗi worker một thế giới | Chỉ DB giữ business state; pool/worker sizing; rate limit chuyển Redis/PG nếu cần |
| Deadlock / timeout | Không có `statement_timeout`, `lock_timeout`, retry policy | Request treo có thể giữ connection | `SET LOCAL statement_timeout/lock_timeout`; retry 40001/40P01 jitter; thứ tự lock cố định session → pending → document |
| Connection pooling | `psycopg.connect` mỗi lần (`students.py:32`, `memory.py:102,116,129`); một connection dài hạn (`pg_store.py:29`) | Thiếu pool; max_connections dễ cạn | Pool min/max cấu hình; read pool riêng cho student repo; PgBouncer session-mode nếu cần |

---

## 11. Docker / environment changes

### 11.1 Hiện trạng vs. mục tiêu

| Biến | Hiện trạng | Giá trị mục tiêu (không chứa secret) | Ghi chú |
|---|---|---|---|
| `DATABASE_URL` | Compose override, host `db` (`docker-compose.yml:31`, prod `:29`); `.env.example` dùng `localhost` | `postgresql://<user>:<secret>@db:5432/<db>` | Trong container luôn dùng hostname `db`, không `localhost`. |
| `SESSION_STORE` | `postgres` ở cả dev/prod | `postgres` | Giữ. |
| `STUDENT_SOURCE` | dev `${STUDENT_SOURCE:-json}`; prod không set | `postgres` | Phải set rõ ở cả hai compose. |
| `VECTOR_STORE` | Không set trong compose; default `memory` | `pgvector` | Phải set rõ; nếu không, API vẫn đọc `.index/`. |
| `EMBEDDING_PROVIDER` | Chỉ trong `.env.example`, default code `hash` | `gemini` hoặc `sentence-transformers` (`hash` chỉ dev) | Quyết định theo môi trường. |
| `EMBEDDING_DIM` | 768 trong `.env.example`; code default 768 | Khớp model/profile (vd 768) | Phải khớp cột `vector(dim)` và `embedding_profiles.dim`. |
| `STUDENTS_DATABASE_URL` | Được code hỗ trợ (`students.py:52`, `cli.py:75`), compose không set | DSN read-only role, host `db` | Least privilege cho student repo. |
| `API_WRITE_TOOLS` | Mặc định `0` (`app.py:40`) | `0` khi chưa có approval durable | Bật sau milestone 4. |
| Mới: `DB_POOL_MIN/MAX`, `DB_STATEMENT_TIMEOUT_MS`, `DB_LOCK_TIMEOUT_MS`, `MIGRATION_DSN` | — | setting hợp lý; không secret trong docs | Dùng chung cho mọi repository. |

### 11.2 Compose thay đổi cần thiết

1. Thêm service `migrate` một-shot (`alembic upgrade head`), API `depends_on` completion.
2. Bỏ hoặc thu hẹp mount `./db/schema.sql:/docker-entrypoint-initdb.d/init.sql` — init script chỉ chạy khi volume mới, gây giả tưởng "schema đã đúng".
3. Giữ `healthcheck` DB; bổ sung healthcheck API kiểm tra migration version + DB connectivity (không chỉ `store.count()` như `app.py:126-134` hiện tại).
4. Prod: DB không expose cổng (đã đúng); api chỉ qua Caddy (đã đúng); mount `./runs` nên tách artifact/debug khỏi business data.
5. Dockerfile: cài `alembic` (extra `pg` hoặc `migrate`), tạo non-root user, không copy `.env` vào image (`.dockerignore` cần kiểm tra thêm — `UNKNOWN / NEEDS VERIFICATION`).

---

## 12. Test strategy

| Nhóm | Test đã có | Test cần bổ sung |
|---|---|---|
| Unit | `test_cache.py`, `test_tools.py`, `test_sessions.py` (memory), `test_retrieval.py`, `test_auth.py`, `test_authorization.py`, `test_api_extras.py` (pending RAM one-shot/expire) | Unit cho `PendingRepository` transition matrix, idempotency key, `AuditService` hash chain, `EmbeddingProfile` validation |
| Repository integration | `tests/test_students_db.py` (JSON vs PG, injection, source switch), `tests/test_sessions.py::test_pg_session_store_lifecycle`, `tests/test_pgvector.py` | Tách fixture dùng **ephemeral DB riêng**, thay `DROP TABLE` bằng truncate-safe fixture hoặc schema per test; test `get_for_user`, RLS |
| PostgreSQL integration | Có nhưng chỉ chạy khi `PG_TEST_DSN`; CI integration job mới chạy `test_students_db.py` (`ci.yml:25-53`) | CI chạy cả session + pgvector + migration + approval tests trên service Postgres có `vector` extension |
| Migration | **Không có** | `alembic upgrade head` trên DB trống; upgrade từ baseline cũ (có sẵn 3 bảng); `downgrade` trên staging; assert `alembic current == head`; backup/restore drill |
| Concurrent approval | **Không có** | 50 thread cùng `/confirm` một action → đúng 1 `executed`, 49 conflict/404; kill-worker giữa `executing` → reconciliation; idempotency key duplicate |
| Concurrent session | **Không có** | 2 request cùng `session_id` → không lost turn; optimistic version retry; ownership 403 |
| RAG persistence/restart | Có `test_pgvector.py` fingerprint/idempotent ingest | Restart app → retrieval vẫn chạy; ingest fail giữa chừng → document version old vẫn active; re-embed profile switch |
| Authorization isolation | Có RBAC HTTP tests | Student A không đọc session/student/pending của B; user có `documents:search` không retrieve chunk `visibility=restricted`; RLS bypass test |
| Backup/restore | **Không có** | `pg_dump` → simulate loss → restore → count + alembic version + golden set |
| E2E | `test_demo_and_api.py`, `test_orchestrator.py`, `test_streaming.py` | E2E với `SESSION_STORE=postgres`, `STUDENT_SOURCE=postgres`, `VECTOR_STORE=pgvector`, multi-worker (≥2 uvicorn workers) |

**Lưu ý an toàn khi chạy test**: `tests/test_students_db.py:34`, `tests/test_sessions.py:69`, `tests/test_pgvector.py:18` dùng `DROP TABLE`. Chỉ chạy khi `PG_TEST_DSN` trỏ tới DB ephemeral. Trong audit này `PG_TEST_DSN` được để trống nên các test đó bị skip.

---

## 13. Risk register / Findings

> Mỗi findings có file:dòng, bằng chứng, tác động, đề xuất. `F-23` là trạng thái working tree hiện tại (user-owned), không phải code được sửa bởi audit.

| ID | Priority | File / dòng | Bằng chứng | Tác động | Đề xuất xử lý |
|---|---|---|---|---|---|
| F-01 | **P0** | `confirmations.py:27-58`, `app.py:64,202-228` | `_items: dict`, `take()` xoá entry trước execute; restart mất toàn bộ pending | Mất approval, multi-worker không consistency, không recovery sau crash | `pending_actions` + atomic `UPDATE ... WHERE status='pending' RETURNING` + `approval_events` |
| F-02 | **P0** | `tools/builtin.py:153-159` | Ghi `runs/leave_requests.jsonl`, `rid = LR-{int(time.time())}` | Business record ngoài DB; ID collide trong cùng giây; không transaction/ACL | `leave_requests` table, UUID/sequence, insert trong transaction của approval |
| F-03 | **P0** | `retrieval/pg_store.py:26-31,61-118` | Một `self.conn` autocommit dùng cho mọi operation; sync endpoints chạy threadpool | Cross-request transaction/connection unsafe, corruption/crash | `ConnectionPool`; `with pool.connection()`; `autocommit=False` |
| F-04 | P1 | `pg_store.py:71-73`, `pipeline.py:64-65` | `delete_doc` là 2 DELETE autocommit, rồi `add()` transaction riêng | Ingest fail → tài liệu mất khỏi index, file vẫn còn | Một transaction + advisory lock; soft-delete active version |
| F-05 | **P0** | `tools/builtin.py:20-46`, `pipeline.py:79-87`, `pg_store.py:47-58` | Filter chỉ `year/doc_type` từ LLM; không có `principal`, không có ACL column | Bất kỳ user có `documents:search` đọc mọi chunk | `documents.visibility/owner`, RLS + mandatory predicate từ Principal |
| F-06 | P1 | `agent/memory.py:113-150`, `app.py:148-150,169-171` | `get()` trả session theo id bất kể `user_id`; app check sau khi đã load; upsert không set `user_id` | Cross-user read nếu call path mới quên check; pre-create session ID gây DoS | `get_for_user()`, FK/RLS, `chat_turns` append, version |
| F-07 | P1 | `app.py:209-228`; grep không tìm thấy audit table | `/confirm` không lưu actor/time/result/history | Không audit được approval; vi phạm target | `approval_events`, `audit_logs`, hash chain |
| F-08 | P1 | `config.py:53-59,105-111`, `docker-compose.yml:32-33` | Default `memory`/`json`; compose chỉ override `SESSION_STORE` | Deployment vẫn dùng file JSON/`.index` dù có DB | Set rõ 4 biến ở compose; fail-fast nếu config không khớp target |
| F-09 | P1 | `schema.sql:1-33`, `memory.py:99-111`, `pg_store.py:26-44` | DDL rải rác, `CREATE TABLE IF NOT EXISTS` runtime, init script chỉ cho volume mới | DB cũ không nâng cấp được; worker race lúc tạo bảng | Alembic + service `migrate`, bỏ DDL runtime |
| F-10 | P1 | `students.py:58-76` | Upsert student nhưng chỉ delete `leave_history` của student có trong JSON; không count check | Student xoá khỏi JSON vẫn tồn tại trong PG; drift không phát hiện | Import idempotent per-key + expected-count + checksum + audit import |
| F-11 | P1 | `config.py:51,104`, `embeddings.py:37-39,118-121`, `pg_store.py:37-44` | Fingerprint chỉ `{embedder,dim}`; ST embedder bỏ `settings.embedding_dim`; index name cố định | Đổi model cùng name/dim → trộn vector; đổi dim → index/column conflict | `embedding_profiles` + fingerprint đầy đủ + rebuild procedure |
| F-12 | P1 | `students.py:32`, `memory.py:102,116,129`, `pg_store.py:29` | Không pool, không statement_timeout, không retry serialization | Cạn connection, request treo, lỗi 40001 không recover | Pool + timeout + retry policy |
| F-13 | P1 | `db/readonly_role.sql:5-8`, `docker-compose.yml:7-9,31` | Role reader có password placeholder; app dùng superuser `postgres` | Least privilege vi phạm; prompt injection có thể ghi DB | Provision role riêng, grant tối thiểu, RLS |
| F-14 | P2 | `docker-compose.yml:7-9`, `.env.example:16,20` | Dev default `DB_PASSWORD=postgres`; DSN trong env | Secret lộ dev; không rotate được | Secret manager/default fail trong prod |
| F-15 | P2 | `agent/memory.py:38,147` | `uuid4().hex[:10]` = 40-bit, client-supplied `session_id` tới 64 ký tự | Collision/pre-create session | UUID đầy đủ, server-issued, prefix tenant/user |
| F-16 | P2 | `ratelimit.py:9-37`, `cache.py:62-148` | RAM state | Multi-worker rate limit/cache khác nhau | Giữ cache RAM; rate limit chuyển shared nếu cần |
| F-17 | P2 | `observability.py:457-468`, `online_eval.py:73-76`, `rag_eval.py:226-229` | Trace/eval JSONL | Telemetry dễ bị nhầm với business audit | Tách rõ: trace/eval giữ ngoài PG; business result vào PG |
| F-18 | P2 | `authorization.py:55-95` | RBAC bindings từ env | Worker lệch config → lệch quyền | Shared config/DB-backed roles |
| F-19 | P2 | `pipeline.py:68-76`, `chunking.py:131-145` | `doc_id = f.stem` | Hai file cùng tên ở thư mục khác ghi đè | `documents.id` ổn định từ checksum/path hash |
| F-20 | P2 | `pg_store.py:42,53-57` | GIN trên `metadata`, nhưng query dùng `metadata->>` | Index metadata không được dùng; filter chậm | Dùng `@>`/`?` với jsonb_path_ops hoặc btree expression |
| F-21 | P1 | `pg_store.py:35-40`, `chunking.py:41-50`, `pipeline.py:61-76` | Không có `documents`, checksum, status, version, ACL, file path | Không quản lý lifecycle tài liệu; không đáp ứng target metadata | Thêm `documents/document_versions/rag_index_state` |
| F-22 | P3 | `frontend/index.html:78,82` | `runs`, `sessionId` trong localStorage | Client state, không phải source of truth; chấp nhận được | Giữ; làm rõ trong docs |
| F-23 | **P0** (working tree) | `orchestrator.py:17`, git status: `D src/agentic_rag/llm/traced.py`, `?? src/agentic_rag/tools/traced.py` | Import `..llm.traced` nhưng file đã bị xoá; test collection và app import fail | Ứng dụng không chạy được ở trạng thái hiện tại | Chủ sở hữu working tree quyết định rename/sửa import; audit không can thiệp |

---

## 14. Implementation roadmap (tóm tắt)

Chi tiết từng milestone xem `docs/architecture/postgresql_migration_roadmap.md`.

1. **M1 — Alembic baseline + migration service + backup** (nên làm đầu tiên): tạo upgrade path an toàn trước khi đụng dữ liệu.
2. **M2 — Students source switch + import idempotent**.
3. **M3 — Session ownership + append-only turns + pool**.
4. **M4 — Pending actions/approvals/audit/leave_requests vào PG**.
5. **M5 — RAG documents/versions + transactional ingest + ACL**.
6. **M6 — Embedding profiles + rebuild HNSW**.
7. **M7 — Least privilege, RLS, secret hygiene, retention**.
8. **M8 — Multi-worker E2E + backup/restore drill + cutover**.

Milestone 4 và 5 là điểm chặn để bật lại `API_WRITE_TOOLS` và `VECTOR_STORE=pgvector` trong production.

---

## 15. Kết quả test, phạm vi đã đọc, xác nhận

### 15.1 Kết quả test

- Đã cố chạy `python -m pytest -q` (với env overrides: `LLM_PROVIDER=mock`, `EMBEDDING_PROVIDER=hash`, `VECTOR_STORE=memory`, `SESSION_STORE=memory`, `STUDENT_SOURCE=json`, `API_WRITE_TOOLS=0`, `CACHE_MODE=off`, `ONLINE_EVAL_RATE=0`, `TRACE_CONTENT=0`, `PG_TEST_DSN=""`).
  - Lần 1: lỗi `ModuleNotFoundError: jwt` — dependency `PyJWT` khai báo trong `requirements.txt:8` nhưng thiếu trong `.venv`. Đã cài `PyJWT>=2.8,<3` vào `.venv` (**chỉ môi trường ảo, không sửa source/config**).
  - Lần 2: lỗi collection `ModuleNotFoundError: No module named 'agentic_rag.llm.traced'` — xem F-23. **Không sửa** vì đây là working tree của người dùng.
- Chạy được nhóm test độc lập không cần `conftest`: `pytest --noconftest -q tests/test_ab_test.py tests/test_eval_report.py tests/test_trace_view.py` → **12 passed**.
- Không chạy `tests/test_students_db.py`, `tests/test_sessions.py::test_pg_session_store_lifecycle`, `tests/test_pgvector.py` vì `PG_TEST_DSN` để trống؛ các test này có `DROP TABLE` và chỉ an toàn trên DB ephemeral.
- Không chạy lệnh destructive nào (`docker compose down -v`, `DROP DATABASE`, `TRUNCATE`, git reset/clean).

### 15.2 File đã đọc (implementation & cấu hình)

`pyproject.toml`, `requirements.txt`, `docker-compose.yml`, `deploy/docker-compose.prod.yml`, `Dockerfile`, `db/schema.sql`, `db/readonly_role.sql`, `.env.example`, `.github/workflows/ci.yml`, `.dockerignore` (kiểm tra tồn tại), `README.md` (tham chiếu), `docs/ARCHITECTURE.md`, `docs/UPGRADE_PATH.md`, `frontend/index.html`.

Source: `src/agentic_rag/{app,auth,authorization,cache,cli,config,confirmations,factory,observability,online_eval,rag_eval,eval_report,ratelimit,students,trace_view}.py`; `src/agentic_rag/agent/{orchestrator,memory,evidence,summarizer,react,planner,critic,router,guardrails}.py`; `src/agentic_rag/retrieval/{pg_store,stores,pipeline,embeddings,chunking,__init__}.py`; `src/agentic_rag/tools/{base,builtin,traced,__init__}.py`; `src/agentic_rag/llm/{base,mock,gemini_client,anthropic_client}.py`.

Tests: `tests/conftest.py`, `test_ab_test.py`, `test_api_extras.py`, `test_auth.py`, `test_authorization.py`, `test_cache.py`, `test_eval_report.py`, `test_m0_foundation.py`, `test_online_eval.py`, `test_pgvector.py`, `test_sessions.py`, `test_students_db.py`, `test_tools.py`, `test_trace_view.py`.

Dữ liệu chỉ liệt kê tên/số lượng file: `data/`, `runs/`, `.index/` — không đọc nội dung `.env` thật và không in dữ liệu sinh viên.

### 15.3 File đã tạo

- `docs/architecture/postgresql_migration_audit.md` (file này)
- `docs/architecture/postgresql_migration_roadmap.md`

### 15.4 Xác nhận

- **Không sửa source code, schema, docker config hay file dữ liệu nào.**
- **Không xoá database, volume, file người dùng; không commit/push.**
- Trạng thái `git status --porcelain` trước và sau audit **giống hệt** (các thay đổi/untracked có sẵn từ trước được giữ nguyên). Khoảng thay đổi duy nhất ngoài 2 file docs là cài dependency `PyJWT` vào `.venv` để thử chạy test.
- Các kết luận `UNKNOWN / NEEDS VERIFICATION`: ingestion PDF/DOCX/object storage; nội dung image `.dockerignore` chi tiết; số worker thực tế trong production; liệu có tài liệu restricted nào trong corpus thật không.

### 15.5 Đề xuất milestone đầu tiên

**Triển khai M1 — Alembic baseline + migration service + backup trước tiên.** Lý do: mọi milestone sau đều đổi schema/data; nếu chưa có versioning, rollback và backup thì không thể đảo ngược an toàn. M1 không yêu cầu di chuyển dữ liệu nghiệp vụ ngay, nên rủi ro thấp nhất và tạo điều kiện test migration trên DB ephemeral.

**Dừng tại đây để chờ phê duyệt báo cáo trước khi bắt đầu implementation.**
