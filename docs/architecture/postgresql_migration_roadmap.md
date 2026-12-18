# Roadmap triển khai: PostgreSQL-centric Data Architecture cho CampusOps AI

- **Trạng thái**: Design only. Roadmap này **chưa được thực hiện**; chờ phê duyệt báo cáo tại `docs/architecture/postgresql_migration_audit.md`.
- **Ngày**: 2026-12-17.
- **Nguyên tắc chung**: Mỗi milestone là một đơn vị nhỏ, có thể review/rollback độc lập. Không đụng dữ liệu production khi chưa có M1. Không chạy `DROP/TRUNCATE` trên DB thật; integration test chỉ dùng DB ephemeral qua `PG_TEST_DSN`.
- **Quy ước ưu tiên**: P0 = chặn vận hành an toàn; P1 = chặn chuyển đổi sang PostgreSQL-centric; P2 = cải thiện; P3 = theo dõi.
- **Gate 0 (ngoài phạm vi migration)**: `F-23` — `src/agentic_rag/agent/orchestrator.py:17` import `..llm.traced` nhưng file `src/agentic_rag/llm/traced.py` đang bị xoá trong working tree (`?? src/agentic_rag/tools/traced.py` tồn tại). Chủ sở hữu working tree cần quyết định rename/sửa import. Audit **không can thiệp**. Milestone M1 (migration-only) có thể bắt đầu trước; M2 trở đi cần Gate 0 để chạy full test/E2E.

---

## 0. Dependency graph & cutover gates

```mermaid
flowchart LR
  M1["M1 Alembic baseline<br/>migrate service + backup"] --> M2["M2 Students source<br/>+ idempotent import"]
  M1 --> M3["M3 Session ownership<br/>+ append-only turns + pool"]
  M2 --> M4["M4 Pending/approval<br/>+ audit + leave_requests"]
  M3 --> M4
  M4 --> M5["M5 Documents/versions<br/>+ transactional ingest + ACL"]
  M3 --> M5
  M5 --> M6["M6 Embedding profiles<br/>+ HNSW rebuild"]
  M4 --> M7["M7 RLS + least privilege<br/>+ secret hygiene"]
  M5 --> M7
  M6 --> M8["M8 Multi-worker E2E<br/>+ restore drill + cutover"]
  M7 --> M8
```

| Gate | Điều kiện để đi tiếp | Nếu không đạt |
|---|---|---|
| G1 sau M1 | `alembic current == head` trên DB trống **và** DB baseline cũ; backup `pg_dump -Fc` restore được | Dừng; không đổi code persistence |
| G2 sau M2 | JSON vs PG đối chiếu count/checksum; `STUDENT_SOURCE=postgres` chạy ổn | Giữ `STUDENT_SOURCE=json`; không cutover |
| G3 sau M3 | Không lost turn khi 2 request cùng session; cross-user 403 ở repository | Giữ `SESSION_STORE=memory` |
| G4 sau M4 | 50 confirm đồng thời → đúng 1 side-effect; restart vẫn list được pending | Giữ `API_WRITE_TOOLS=0` |
| G5 sau M5 | Ingest fail giữa chừng → version cũ vẫn active; ACL chặn restricted chunk | Giữ `VECTOR_STORE=memory` |
| G6 sau M6 | Golden set retrieval đạt ngưỡng cũ; profile switch không mixed vector | Giữ profile cũ |
| G7 sau M7 | Role app không có DDL/DELETE audit; RLS bypass test fail như kỳ vọng | Không expose service mới |
| G8 sau M8 | Restore drill + multi-worker E2E pass | Không dừng `MemoryStore`/JSON fallback |

**Cutover rule**: Mỗi domain chỉ đổi flag sau khi gate của chính domain đó pass. Không bật tất cả flag cùng lúc. Luôn giữ fallback một release để rollback config-only.

---

## M1 — Alembic baseline, migration service và backup

### Goal
Tạo đường nâng cấp schema có version, có rollback và có backup trước khi đụng vào dữ liệu nghiệp vụ. Loại bỏ việc runtime tự `CREATE TABLE` (`db/schema.sql:1-33`, `agent/memory.py:99-111`, `retrieval/pg_store.py:26-44`).

### Files / modules (dự kiến)
- `alembic.ini` (mới), `db/migrations/env.py`, `db/migrations/versions/0001_adopt_baseline.py`.
- `db/migrations/versions/0002_tenant_audit_columns.py` — chỉ tạo cột/bảng audit, chưa đổi hành vi app.
- `docker-compose.yml`, `deploy/docker-compose.prod.yml` — thêm service `migrate`, `depends_on`.
- `Dockerfile` — cài dependency migration (extra `pg`/`migrate`).
- `scripts/backup_db.ps1` hoặc `scripts/backup_db.sh` (mới) — `pg_dump -Fc`.

### Dependencies
- Gate 0 không bắt buộc cho DDL thuần, nhưng cần để chạy full test.
- Không依赖 M2–M8.
- Biến: `DATABASE_URL`, `MIGRATION_DSN`; **không đọc/in `.env` thật trong audit**, deployment dùng `env_file`.

### Tasks
1. Thêm Alembic config, `env.py` lấy DSN từ env; fail-fast nếu thiếu.
2. Revision `0001`: `CREATE EXTENSION IF NOT EXISTS vector`; adopt 3 bảng hiện có bằng `CREATE TABLE IF NOT EXISTS` trong migration, không xoá dữ liệu.
3. Revision `0002`: thêm `tenant_id/version/created_at/updated_at/deleted_at` cho `students`, `leave_history`, `chat_sessions`; tạo `audit_logs` (chưa có app ghi).
4. Thêm service `migrate`: `command: ["alembic","upgrade","head"]`, `depends_on db service_healthy`; API `depends_on migrate service_completed_successfully`.
5. Giữ `db/schema.sql` chỉ cho bootstrap extension/role hoặc bỏ mount init; cập nhật comment rằng không còn là schema source of truth.
6. Thêm script backup trước upgrade + verify `pg_restore --list`; retention 30 ngày; **không** tự downgrade production khi lỗi.
7. Health API trả `migration_version` từ `alembic current` (chỉ version, không DSN/secret).

### Tests
- `alembic upgrade head` trên DB ephemeral trống.
- `alembic upgrade head` trên DB ephemeral đã có baseline 3 bảng (giả DB cũ) → assert row count không đổi.
- `alembic downgrade base` trên ephemeral → upgrade lại.
- `pg_dump -Fc` → `pg_restore --list` → restore sang DB ephemeral khác → `alembic current == head`.
- Non-mutating local: `pytest --noconftest -q tests/test_ab_test.py tests/test_eval_report.py tests/test_trace_view.py`.

### Acceptance criteria
- [ ] Không còn `CREATE TABLE/EXTENSION` trong runtime code path (`app.py`, `memory.py`, `pg_store.py`).
- [ ] `alembic current`, `heads`, `history` chạy được; mọi revision có `upgrade()` **và** `downgrade()` được review.
- [ ] API không start được nếu migration chưa completed — fail rõ ràng, không silently dùng schema cũ.
- [ ] Backup file tồn tại trước mỗi upgrade và verify thành công.
- [ ] Không có lệnh destructive chạy trên DB thật trong test.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| Adopt baseline lệch schema thực tế | P1 | So sánh `information_schema` trên staging; revision chỉ `ADD COLUMN IF NOT EXISTS`; không ALTER type có index. |
| Migration service chạy trước DB sẵn sàng | P1 | `pg_isready` healthcheck + `condition: service_healthy`. |
| Nhiều worker cùng upgrade | P1 | Chỉ một service `migrate`; API phụ thuộc completion, không gọi `upgrade()` lúc import. |
| Backup chiếm disk | P2 | Retention + alert dung lượng; không xoá trong migration script tự động. |

---

## M2 — Students source switch và importer idempotent

### Goal
PostgreSQL là nguồn hồ sơ sinh viên/lịch sử bảo lưu; JSON chỉ làm seed. Thay `DELETE + INSERT` hiện tại (`students.py:73-75`) bằng upsert theo key có đối chiếu.

### Files / modules (dự kiến)
- `src/agentic_rag/students.py` — `PgStudentRepo.get_for_user()`, import upsert per key, bỏ prune mặc định.
- `scripts/import_students.py` (mới) — CLI import có `--dry-run`, `--expected-count`, `--checksum`, `--prune` mặc định off.
- `src/agentic_rag/config.py`, `docker-compose.yml`, `deploy/docker-compose.prod.yml` — `STUDENT_SOURCE=postgres`.
- `tests/test_students_db.py` — bổ sung test count/checksum, ownership, import lặp 2 lần.

### Dependencies
- M1 xong (schema có `tenant_id/version`).
- Gate 0 để chạy full suite.

### Tasks
1. `make_student_repo()` fail-fast nếu target là postgres nhưng DSN thiếu; default config vẫn `json` till cutover.
2. Sửa `load_students_to_pg()`: upsert `students` theo `student_id`; upsert `leave_history` theo `(student_id, semester)`; không xoá row ngoài file trừ `--prune`.
3. Mỗi batch là một transaction; row invalid vào bảng quarantine/log, không làm whole import fail.
4. Sau import so sánh `count(students)`, `count(leave_history)`, `gpa`, `total_leave_semesters` với JSON; ghi 1 `audit_logs` cho lần import.
5. Thêm `get_for_user(user_id, student_id)` dùng ownership predicate; tool layer tiếp tục truyền `ctx.user_id` (`builtin.py:131-142`).
6. Set `STUDENT_SOURCE=postgres` ở cả dev/prod; set `STUDENTS_DATABASE_URL` tới read-only role.

### Tests
- `test_json_repo_basic`, injection test, source switch test hiện có (`tests/test_students_db.py:18-26`).
- Chạy import 2 lần liên tiếp → count không đổi, checksum không đổi.
- Student A gọi `get_for_user("A","SV002")` → `None/403`; repo không trả hồ sơ B.
- `--prune` không truyền → student bị xoá khỏi JSON vẫn còn trong PG (chủ đích).
- Chỉ chạy PG test khi `PG_TEST_DSN` trỏ ephemeral (test hiện có `DROP TABLE` tại `tests/test_students_db.py:34`).

### Acceptance criteria
- [ ] `STUDENT_SOURCE=postgres` chạy đầy đủ `eval-e2e`/API mà không đọc `data/students.json` runtime.
- [ ] Import idempotent, có expected-count/checksum report, không silent drift.
- [ ] Mọi truy cập hồ sơ có ownership check ở repository, không chỉ tool.
- [ ] Rollback config-only về `json` vẫn pass test.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| JSON/PG drift không phát hiện | P1 (F-10) | expected-count + checksum + audit import; không prune mặc định. |
| `student_id` client gửi tới tool | P1 (F-06) | Tool parameter whitelist (`tools/base.py:72-88`), repo method dùng principal. |
| Read role chưa tồn tại | P2 | M7 provision role; tạm dùng DSN riêng nhưng grant `SELECT` only. |

---

## M3 — Session ownership, append-only turns và connection pool

### Goal
Chuyển `chat_sessions.turns` jsonb overwrite (`agent/memory.py:117-123`) sang `chat_turns` append-only; chặn cross-user read và lost update; tạo nền pool dùng chung.

### Files / modules (dự kiến)
- `db/migrations/versions/0003_chat_turns.py` (mới).
- `src/agentic_rag/agent/memory.py` — `PgSessionStore.get_for_user`, `append_turn`, optimistic `version`.
- `src/agentic_rag/db.py` (mới) — `ConnectionPool`, statement/lock timeout, retry 40001/40P01.
- `src/agentic_rag/agent/summarizer.py` — summary ghi row riêng, không overwrite turns.
- `tests/test_sessions.py` — test PG lifecycle, ownership, concurrent append.

### Dependencies
- M1; Gate 0.
- M4 dùng chung pool từ M3; M5 cũng dùng pool.

### Tasks
1. Migration tạo `chat_turns(tenant_id, session_id, seq, role, content, metadata, created_at)`; backfill từ `turns` jsonb theo `seq` chẵn/lẻ.
2. Giữ cột `turns` làm read-model tạm một release; không drop trong cùng revision tạo bảng.
3. `get_for_user(session_id, user_id)` filter ngay tại SQL; app vẫn giữ check 403 hiện có (`app.py:148-150`) như defence-in-depth.
4. `append_turn()` insert `chat_turns` + `UPDATE chat_sessions SET version=version+1 WHERE version=:expected RETURNING version`; retry trên conflict.
5. `db.py`: pool min/max, `SET LOCAL statement_timeout/lock_timeout`, retry serialization với jitter, thứ tự lock cố định `session → pending → document`.
6. Session ID do server phát UUID đầy đủ; client-supplied ID vẫn cho phép nhưng validate độ dài/prefix tenant/user (`memory.py:147`).

### Tests
- `test_session_turns_and_history`, `test_session_on_update_callback` hiện có.
- 2 thread cùng append một session → both turn tồn tại, version tăng đúng 2.
- `get_for_user(session_of_B, user=A)` → không trả nội dung.
- Restart app → history đọc từ `chat_turns`; cột `turns` cũ không được ghi thêm.
- PG session test chỉ với `PG_TEST_DSN` ephemeral (`tests/test_sessions.py:69` có `DROP TABLE`).

### Acceptance criteria
- [ ] Không còn lối upsert toàn bộ `turns` khi `SESSION_STORE=postgres`.
- [ ] Concurrency test không lost update; ownership enforcement ở SQL.
- [ ] Mọi repository PG dùng pool, không tự `psycopg.connect` rời rạc (`students.py:32`, `memory.py:102,116,129` được thay).
- [ ] Rollback config-only về `SESSION_STORE=memory` vẫn pass unit test.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| Backfill jsonb sai thứ tự | P1 | Script backfill có assert số turn chẵn/lẻ; đối chiếu vài session mẫu trước cutover. |
| Optimistic retry gửi lại tool side-effect | P1 | Retry chỉ cho session append; side-effect nằm M4 có idempotency key. |
| Pool sizing sai với uvicorn workers | P2 | `DB_POOL_MAX * workers < max_connections`; document công thức trong config. |

---

## M4 — Pending actions, approvals, audit và leave requests vào PostgreSQL

### Goal
Xoá hoàn toàn trạng thái duyệt khỏi RAM (`confirmations.py:27-58`, `app.py:64`) và file JSONL (`tools/builtin.py:153-159`). Mọi transition có history, actor, result và idempotency.

### Files / modules (dự kiến)
- `db/migrations/versions/0004_pending_approvals.py` (mới): `pending_actions`, `approval_events`, `tool_executions`, `leave_requests`.
- `src/agentic_rag/confirmations.py` — `PgPendingRepository` thay `dict`; API giữ interface `create/list/take` để app ít đổi.
- `src/agentic_rag/services/approval_service.py`, `services/audit_service.py` (mới).
- `src/agentic_rag/tools/builtin.py` — `submit_leave_request` insert `leave_requests` thay append JSONL.
- `src/agentic_rag/app.py` — `/pending`, `/confirm` dùng repository; audit event trong cùng transaction.
- `tests/test_api_extras.py`, `tests/test_auth.py` — bổ sung restart/multi-worker/concurrency.

### Dependencies
- M1 + M3. M2 khuyến nghị để FK `leave_requests.student_id` đúng source of truth.

### Tasks
1. Tạo enum `pending_status` và bảng theo §7.3 audit (`docs/architecture/postgresql_migration_audit.md`).
2. `take()`: `UPDATE pending_actions SET status='executing', locked_by=:worker, ... WHERE id=:id AND requester_user_id=:principal AND status='pending' AND expires_at>now() RETURNING *`; insert `approval_events('execution_started')` cùng transaction.
3. `approve=True` → trong **một transaction**: mark `executed`, insert `leave_requests` (hoặc `tool_executions` result), insert `approval_events`, insert `audit_logs`.
4. `idempotency_key` unique theo tenant; duplicate confirm trả kết quả cũ thay vì thực hiện lại.
5. Reconciliation job: action `executing` quá lease → `failed/expired` + event; không tự execute lại side-effect không có idempotency key.
6. `/pending` list từ DB filter `requester_user_id`; response shape giữ nguyên cho frontend (`frontend/index.html:145-157`).
7. `API_WRITE_TOOLS` vẫn `0` cho tới khi G4 pass.

### Tests
- Test transition matrix: pending → executing → executed/failed/rejected/expired; transition không hợp lệ bị từ chối.
- 50 thread cùng confirm một action → đúng 1 `executed`, 49 conflict/404; đúng 1 `leave_requests` row.
- Restart app giữa `executing` → `/pending` vẫn thấy trạng thái; reconciliation ghi event.
- Duplicate `idempotency_key` → không tạo đơn thứ 2.
- User A confirm action của B → 403; permission `PENDING_CONFIRM_SELF` vẫn enforce.
- Không chạy test có `DROP TABLE` trên DB thật; dùng ephemeral.

### Acceptance criteria
- [ ] `runs/leave_requests.jsonl` không còn được ghi bởi code path runtime.
- [ ] Không còn `_pending` dict/module-level state (`app.py:64`).
- [ ] Mọi approval có actor/thời điểm/result/history trong PG.
- [ ] Multi-worker confirm consistency pass; restart recovery pass.
- [ ] `API_WRITE_TOOLS=1` chỉ bật sau G4.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| Double side-effect khi retry sau crash | P0 (F-01/F-02) | Idempotency key + unique constraint; execution record trong cùng transaction. |
| Lock giữ lâu do LLM/tool chạy trong transaction | P1 | Chỉ giữ lease ngắn; tool execution ngoài transaction, ghi result bằng update có `version`; lease timeout. |
| Audit log bị update/xoá | P1 | Revoke `UPDATE/DELETE` khỏi app role (M7), hash chain. |
| Frontend kỳ vọng shape cũ | P2 | Giữ shape response, thêm field mới không breaking. |

---

## M5 — Documents/versions, transactional ingest và ACL retrieval

### Goal
Đưa metadata tài liệu và lifecycle vào PG; ingest có transaction; retrieval enforce ACL từ Principal, không từ LLM (`tools/builtin.py:20-46`, `pg_store.py:47-58`).

### Files / modules (dự kiến)
- `db/migrations/versions/0005_documents_versions.py` (mới): `documents`, `document_versions`, `rag_index_state`, cột ACL/profile trên `rag_parents/rag_chunks`.
- `src/agentic_rag/retrieval/pg_store.py` — dùng pool M3, transaction, `_where` whitelist + ACL predicate.
- `src/agentic_rag/retrieval/pipeline.py` — `ingest_document()` một transaction + advisory lock; fingerprint đọc từ DB.
- `src/agentic_rag/tools/builtin.py` — truyền Principal/ACL vào `pipeline.retrieve`.
- `src/agentic_rag/agent/orchestrator.py` — `ToolContext` mang roles/tenant (`tools/base.py` mở rộng nếu cần).
- `tests/test_pgvector.py`, `tests/test_tools.py` — bổ sung ACL/fail-atomic.

### Dependencies
- M1, M3. M4 không bắt buộc nhưng nên xong để audit event thống nhất.

### Tasks
1. Tạo `documents(source_uri, checksum_sha256, status, owner_user_id, visibility, ...)`; **không lưu binary PDF/DOCX**.
2. `doc_id` không còn là `f.stem` (`pipeline.py:70`); dùng hash của `(tenant, source_uri)` hoặc uuid, lưu front-matter vào metadata.
3. Ingest một document version: insert version + parents + chunks + index_state trong **một transaction**, lấy `pg_advisory_xact_lock(hashtext(doc_id))`; active version chỉ chuyển sau commit.
4. Sửa rng buộc ACL: mọi query có `tenant_id = current_setting('app.tenant_id')` AND `(visibility='public' OR owner_user_id=:principal OR :principal IN allowed_roles)`. Filter `year/doc_type` vẫn whitelist.
5. `_where` key whitelist cố định; value luôn `%s`; dùng `@>` thay vì `->>` để dùng GIN (`pg_store.py:42,53-57`, F-20).
6. Bỏ DDL runtime khỏi `PgVectorStore.__init__`; dimension đến từ profile (M6), migration tạo index.
7. Set `VECTOR_STORE=pgvector` ở compose chỉ sau G5.

### Tests
- Ingest fail giữa chừng (inject exception) → version cũ vẫn indexed, version mới `failed`.
- User có `documents:search` nhưng không có quyền restricted → retrieve trả 0 restricted chunk.
- Two concurrent ingest cùng `doc_id` → không duplicate active version, không chết deadlock.
- Restart app → retrieve vẫn chạy từ PG, không đọc `.index/`.
- Golden retrieval set (`tests/test_pgvector.py:24-26`) ≥ ngưỡng hiện tại (0.9 / no-answer 1.0).
- PG vector test chỉ chạy với `PG_TEST_DSN` ephemeral có extension `vector`.

### Acceptance criteria
- [ ] `VECTOR_STORE=pgvector` không còn fallback im lặng sang `MemoryStore`.
- [ ] Không có runtime `CREATE INDEX/CREATE TABLE` trong `pg_store.py`.
- [ ] ACL enforced ở store; test bypass tool-layer vẫn bị chặn.
- [ ] Ingest atomic + restart persistence pass.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| Mixed profile/vector dimension | P1 (F-11) | M6 profile ID bắt buộc trên mọi chunk; không switch trong M5. |
| Query chậm do predicate mới | P2 | Partial index `rag_chunks_acl`, GIN metadata, tsvector; đo explain plan. |
| PDF/DOCX ngoài `data/docs` chưa rõ | P1 / UNKNOWN | `UNKNOWN / NEEDS VERIFICATION`: inventory tài liệu thật trước cutover; roadmap chỉ định nghĩa metadata/path key. |
| Client gửi filter lạ | P2 | Whitelist key, reject unknown thay vì pass-through. |

---

## M6 — Embedding profiles và rebuild HNSW an toàn

### Goal
Tách "model embedding" khỏi cột `vector(dim)` cố định; đổi model/dim không làm trộn vector hay conflict index (`config.py:51,104`, `embeddings.py:37-39,118-121`, `pg_store.py:37-44`).

### Files / modules (dự kiến)
- `db/migrations/versions/0006_embedding_profiles.py` (mới).
- `src/agentic_rag/retrieval/embeddings.py` — fingerprint đầy đủ provider/model/dim/parser/config hash.
- `src/agentic_rag/retrieval/__init__.py`, `pipeline.py` — `profile_id` thay cho `_check_fingerprint()` (`pipeline.py:53-58`).
- `scripts/rebuild_embedding_profile.py` (mới) — backfill background + swap view.
- `tests/test_pgvector.py` — test profile switch.

### Dependencies
- M5. Không cần M4/M7 cho rebuild, nhưng cutover cuối cùng nằm M8.

### Tasks
1. Tạo `embedding_profiles(id, provider, model, dim, fingerprint, is_active)`; seed profile hiện tại, assert fingerprint khớp corpus.
2. Mọi `rag_chunks` gắn `embedding_profile_id`; index HNSW partial theo từng profile, tạo trong migration.
3. Đổi embedding: tạo profile mới + bảng/index mới, giữ profile cũ online; re-embed theo `document_versions`; cập nhật `rag_index_state`.
4. Chạy golden set trên profile mới; chỉ sau pass mới `is_active=true` và archive profile cũ ở release sau.
5. `EMBEDDING_PROVIDER=hash` chỉ cho dev/test; prod fail-fast nếu `hash` hoặc dim không khớp profile active.

### Tests
- Đổi model cùng dim → fingerprint khác → profile mới được tạo, không ghi đè chunk cũ.
- Đổi dim → migration tạo index/column mới, retrieval profile cũ vẫn chạy trong lượt chuyển đổi.
- Golden set trước/sau switch: recall/no-answer không giảm.
- `alembic upgrade` không drop index profile cũ trong cùng revision.

### Acceptance criteria
- [ ] Không còn `CREATE INDEX IF NOT EXISTS rag_chunks_embedding_idx` cố định trong runtime (`pg_store.py:42`).
- [ ] Fingerprint chống trộn vector khi cùng tên model nhưng khác config.
- [ ] Rebuild có rollback profile-only, không cần restore DB.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| Re-embed tốn API quota/thời gian | P1 | Batch + resume theo `rag_index_state`; chạy ngoài giờ cao điểm. |
| Dim thay đổi làm index conflict | P1 | Không ALTER type; tạo bảng/index mới rồi swap. |
| Profile active lệch giữa worker | P2 | Đọc profile từ DB, cache ngắn có TTL; assert trong health. |

---

## M7 — Least privilege, RLS, secret hygiene và retention

### Goal
Biến các ràng buộc authorization thành DB guarantee; bỏ superuser khỏi app; tách audit khỏi telemetry (`authorization.py:55-95`, `db/readonly_role.sql:5-8`, `docker-compose.yml:7-9,31`).

### Files / modules (dự kiến)
- `db/migrations/versions/0007_rls_privileges.py` (mới).
- `db/roles.sql` (cập nhật) — `campusops_app`, `campusops_reader`, `campusops_auditor`; không placeholder password trong file commit.
- `src/agentic_rag/db.py` — set `app.tenant_id`, `app.user_id` trong mỗi transaction.
- `docker-compose.yml`, `deploy/docker-compose.prod.yml`, `.env.example` (chỉ template, không đọc `.env` thật) — DSN role riêng.
- `docs/architecture/postgresql_migration_audit.md` §9/§11 — cập nhật trạng thái sau khi chốt design.

### Dependencies
- M1 + M4 + M5. M6 nên xong để profile có grant đúng.
- Gate 0 để chạy authorization test.

### Tasks
1. `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` cho mọi bảng có `tenant_id`; policy tenant + user cho `chat_sessions`, `pending_actions`, `rag_chunks`.
2. App role: `SELECT/INSERT/UPDATE` tối thiểu; **không** `DELETE audit_logs`, không DDL; reader role chỉ `SELECT`; auditor role chỉ audit.
3. Revoke superuser `postgres` khỏi `DATABASE_URL` ứng dụng; secret từ secret manager/secret file, không default `postgres/postgres` ở prod.
4. `audit_logs` append-only + hash chain; retention/partition theo tháng nếu volume lớn; xoá theo policy có audit riêng.
5. Kiểm tra `.dockerignore` (đang `UNKNOWN / NEEDS VERIFICATION`) để đảm bảo không copy `.env` vào image.
6. Mọi worker cùng RBAC config hoặc chuyển bindings sang DB; log cảnh báo nếu lệch.

### Tests
- App role cố tình `DELETE FROM audit_logs` → permission denied.
- App role cố tình chọn `tenant_id` khác → RLS trả 0 row.
- Reader role ghi → denied; auditor đọc audit → allowed, đọc students → denied.
- JWT/RBAC tests hiện có (`tests/test_auth.py`, `test_authorization.py`) vẫn pass.
- Secret scan trên repo (không in giá trị thật).

### Acceptance criteria
- [ ] Không còn DSN superuser trong cấu hình deployment.
- [ ] RLS bypass test fail đúng kỳ vọng; ownership test pass.
- [ ] Audit log append-only có hash chain verify được.
- [ ] `.dockerignore` được xác minh loại `.env`.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| RLS policyBlocked query hợp lệ của migrate/backup | P1 | Dùng role bypass cho migration/backup, không cho app; test trên staging. |
| Secret rotate làm downtime | P2 | Hỗ trợ 2 secret song song trong JWT verify window ngắn. |
| RBAC env lệch worker | P2 | Shared config/DB-backed role ở phase sau; health so sánh hash config. |

---

## M8 — Multi-worker E2E, restore drill và cutover

### Goal
Chứng minh hệ thống chạy đúng với PostgreSQL làm nguồn sự thật trong điều kiện giống production, rồi mới bỏ fallback.

### Files / modules (dự kiến)
- `docker-compose.yml`, `deploy/docker-compose.prod.yml` — flags cutover, workers ≥ 2.
- `tests/e2e_postgres.py` (mới) hoặc mở rộng `tests/test_demo_and_api.py`, `test_streaming.py`.
- `scripts/restore_drill.sh` (mới) — restore sang ephemeral DB, không production.
- `docs/architecture/postgresql_migration_audit.md` §15 — cập nhật kết quả nghiệm thu (chỉ doc).

### Dependencies
- M1–M7, G1–G7 pass.

### Tasks
1. Chạy API ≥2 uvicorn workers với `SESSION_STORE=postgres`, `STUDENT_SOURCE=postgres`, `VECTOR_STORE=pgvector`, `AUTH_MODE=jwt`, `API_WRITE_TOOLS=1` sau G4.
2. E2E: login → chat → confirm → leave request → list pending → restart API → verify state vẫn còn; second worker trả cùng kết quả.
3. Load test ngắn: 2 worker × 20 concurrent chat khác session; assert không lost turn, không connection exhausted, không cross-tenant leak.
4. Backup/restore drill: `pg_dump -Fc` staging → simulate loss trên ephemeral → restore → `alembic current == head` → chạy unit + integration + golden set → đối chiếu count.
5. Quan sát 24–72h: metric DB connections, lock wait, P95 latency, approval conflict rate, retrieval latency.
6. Release sau: mới bỏ `JsonStudentRepo`, `MemoryStore`, `PendingActions` dict và cột `turns` read-model; không bỏ trong release cutover.

### Tests
- Full non-mutating local suite trước và sau cutover (như §15.1 audit).
- PG integration suite với `PG_TEST_DSN` ephemeral: students, sessions, pgvector, migration, approval, ACL, RLS.
- E2E multi-worker + restart + restore drill.
- Chaos nhẹ: kill một worker giữa `executing` → reconciliation ghi event, không double submit.

### Acceptance criteria
- [ ] Mọi business data theo §3 audit nằm trong PG; ngoại lệ chỉ telemetry/cache/file gốc có metadata trong PG.
- [ ] Restart/multi-worker không mất pending, session, RAG state.
- [ ] Restore drill pass và có timestamp/người thực hiện trong record nghiệm thu.
- [ ] Rollback config-only về fallback cũ vẫn pass trong release cutover.
- [ ] Không có lệnh destructive chạy trên production trong suốt roadmap.

### Risks
| Risk | Priority | Mitigation |
|---|---|---|
| Cutover quá sớm khi F-21 tài liệu thật chưa inventory | P1 | Giữ fallback và `VECTOR_STORE=memory` tới khi `UNKNOWN` được verify. |
| Hiệu năng PG retrieval thấp hơn memory | P2 | Partial HNSW, explain plan, cache answer RAM giữ nguyên; đo P95 trước/sau. |
| Fallback âm thầm quay lại file | P1 | Health endpoint trả active backend; fail-fast nếu backend != target. |
| Thiếu owner cho F-23 | P0 | Gate 0 phải closed trước E2E; audit không sửa working tree. |

---

## 11. Definition of done tổng hợp

Một milestone chỉ "done" khi có đủ:

- [ ] Tasks listing được thực hiện bởi owner được phê duyệt, không phải bởi audit design-only.
- [ ] Tests chạy trên môi trường ephemeral; log test được lưu nhưng **không chứa secret/PII**.
- [ ] Acceptance criteria checklist đầy đủ evidence (command + kết quả + file/line nếu cần).
- [ ] Migration có backup trước, `alembic current` sau, rollback plan được review.
- [ ] Không thay đổi dữ liệu production ngoài transaction có audit event.
- [ ] Risk register cập nhật trạng thái `open/mitigated/closed`; `UNKNOWN / NEEDS VERIFICATION` chỉ đóng khi có bằng chứng mới.

---

## 12. Đề xuất bắt đầu

Bắt đầu **M1 — Alembic baseline, migration service và backup**. Đây là milestone nhỏ nhất tạo ra khả năng undo cho mọi milestone sau; không di chuyển dữ liệu nghiệp vụ, không bật flag mới, rủi ro thấp nhất. Song song, chủ sở hữu working tree nên xử lý `F-23` (`src/agentic_rag/agent/orchestrator.py:17` ↔ `src/agentic_rag/llm/traced.py` bị xoá) để M2 trở đi có thể chạy full test.

**Dừng tại đây để chờ phê duyệt báo cáo trước khi bắt đầu implementation.**
