# M1.0 – PostgreSQL Migration Architecture Design

- **Trạng thái**: Design only. Task này **không implement** Alembic, không đổi schema/source/test/Docker/env, không kết nối database, không đọc `.env` thật, không chạy backup/restore hay SQL destructive.
- **Ngày**: 2026-12-17.
- **Mốc tham chiếu**: M0.2 đã được chấp nhận. Baseline test `185 passed, 11 skipped, 2 warnings` với `PG_TEST_DSN=""`.
- **Mục tiêu Option A**: PostgreSQL là nguồn sự thật cho dữ liệu nghiệp vụ; file PDF/DOCX gốc stay on disk/object storage; PG lưu metadata, reference, chunk, embedding, history và audit records.
- **Phạm vi M1**: đặt nền migration foundation — schema versioning, role/privilege, connection management, backup/restore và startup ordering. **Không** thêm bảng nghiệp vụ mới (`pending_actions`, `audit_logs`, `documents`, `chat_turns`, v.v.) trong M1; các bảng đó thuộc M2 trở đi theo roadmap.
- **Quy ước**: mọi kết luận không có bằng chứng thực tế được ghi `UNKNOWN / NEEDS VERIFICATION`.

---

## 0. Executive design decisions

| Quyết định | Thiết kế |
|---|---|
| Migration tool | Alembic, dùng SQLAlchemy Core/engine làm cơ chế chạy migration; **không** dùng ORM models trong M1. |
| Schema source of truth | Alembic revisions. `db/schema.sql` chỉ là artifact bootstrap cũ; sau M1 không còn là nguồn định nghĩa runtime. |
| Baseline | `0001_baseline_schema` tạo/đối chiếu đúng 6 bảng hiện có + extension `vector`. **Embedding dimension của baseline hiện là `UNKNOWN / NEEDS VERIFICATION`**; revision chỉ được phát hành sau khi verify và phải hardcode literal đã xác minh, không đọc env/config. `0002_runtime_privileges` cấp grant tối thiểu. |
| Preflight policy | Không bao giờ assume existing DB khớp baseline. Preflight read-only trả một trong năm trạng thái: `EMPTY`, `EXACT`, `ADOPT_REQUIRED`, `DRIFT`, `OWNERSHIP_MISMATCH` (§2.7). `EXACT` bắt buộc có Alembic revision hợp lệ; schema/ownership đúng nhưng thiếu `alembic_version` là `ADOPT_REQUIRED`, chỉ `stamp` sau operator audit. Khác dimension → `DRIFT`, không `stamp`. |
| Secrets | DSN chỉ từ environment/secret manager. Không hardcoded credential trong source, Compose, Alembic ini hay docs. Log chỉ báo lỗi class/host/db đã che password. |
| Roles | Migration role là owner/DDL; application role là runtime DML; import role riêng cho bootstrap; reader role tuỳ chọn cho student source. Không role nào, kể cả migration role, là superuser thường trực; app/import/reader không DDL, không cài extension. |
| Extension privilege | **Trường hợp A**: `campusops_migrator` đã verify có quyền cài `vector` → migration được phép thực hiện. **Trường hợp B**: không có quyền → DBA/operator cài trước, migration chỉ kiểm tra extension. `GRANT CREATE` trên database/schema không chứng minh quyền `CREATE EXTENSION`; không cấp `SUPERUSER` cho app hoặc migration role để giải quyết vấn đề này (§2.4). |
| Connections | Dùng pool do process sở hữu, check-out theo operation/request; **không** giữ một connection autocommit dùng chung. |
| Backup | `pg_dump -Fc` + manifest + checksum trước mỗi upgrade; restore drill trên DB ephemeral riêng với provision role, ownership check và re-apply GRANT; retention off-host. |
| Startup | `db healthy → migrate completed successfully → api`. Migration fail thì API không start; baseline downgrade bị từ chối, production rollback dùng backup/restore đã verify. |

---

## 1. Schema inventory

### 1.1 Executable DDL sources

Quét toàn repo với pattern `CREATE TABLE|CREATE EXTENSION|CREATE INDEX|CREATE ROLE|ALTER TABLE|DROP TABLE|TRUNCATE|GRANT|REVOKE`. Phân loại:

| Nguồn | Loại DDL | Có phải schema source hiện tại? |
|---|---|---|
| `db/schema.sql:4-33` | `CREATE TABLE IF NOT EXISTS students`, `leave_history`, `chat_sessions` | **Legacy artifact**. Hiện chỉ chạy khi volume mới qua mount `/docker-entrypoint-initdb.d` (`docker-compose.yml:14`, `deploy/docker-compose.prod.yml:15`); sẽ bị gỡ mount ở M1.5. Sau cutover Alembic là nguồn schema duy nhất. |
| `src/agentic_rag/agent/memory.py:99-111` | Runtime `CREATE TABLE IF NOT EXISTS chat_sessions` | Có, chạy khi khởi tạo `PgSessionStore` (`auto_init=True`, `memory.py:93-97`). |
| `src/agentic_rag/retrieval/pg_store.py:26-44` | Runtime `CREATE EXTENSION IF NOT EXISTS vector`, 3 bảng `rag_*`, 3 index | Có, chạy khi khởi tạo `PgVectorStore` (`pg_store.py:20-31`). |
| `db/readonly_role.sql:5-8` | `CREATE ROLE`, `GRANT CONNECT/USAGE/SELECT` | Có nhưng là privilege bootstrap, không tạo bảng; chứa password placeholder hardcoded. |
| `tests/test_students_db.py:34`, `tests/test_pgvector.py:18`, `tests/test_sessions.py:69` | `DROP TABLE ... CASCADE` | Không phải schema source; destructive test setup, chỉ an toàn trên DB ephemeral. |
| `tests/test_students_db.py:113` | `DELETE FROM leave_history; DELETE FROM students;` | DML destructive trong test; không tạo schema. |
| `docs/architecture/postgresql_migration_audit.md` và `...roadmap.md` | Nhiều `CREATE/ALTER` trong target design | **Không phải DDL thực thi**. Đây là thiết kế tương lai, không được tính là schema hiện tại. |

Không tìm thấy `schema_migrations`, `alembic_version`, `CREATE SCHEMA`, `ALTER TABLE` hay `TRUNCATE` trong executable source.

### 1.2 Current table inventory

#### `students`

| Property | Giá trị hiện tại | Bằng chứng |
|---|---|---|
| Created by | `db/schema.sql` only | `db/schema.sql:4-14`; mount `docker-compose.yml:14` |
| Columns | `student_id text NOT NULL`<br>`name text NOT NULL`<br>`major text NOT NULL`<br>`gpa_semester numeric(3,2)`<br>`conduct_score integer`<br>`discipline text NOT NULL DEFAULT 'không'`<br>`failed_courses integer NOT NULL DEFAULT 0`<br>`credits_registered integer NOT NULL DEFAULT 0`<br>`current_semester text NOT NULL` | `db/schema.sql:5-13` |
| Primary key | `PRIMARY KEY (student_id)` | `db/schema.sql:5` |
| Foreign keys | Không | — |
| Unique constraints | Không ngoài PK | — |
| Check constraints | `gpa_semester BETWEEN 0 AND 4`<br>`conduct_score BETWEEN 0 AND 100`<br>`failed_courses >= 0`<br>`credits_registered >= 0` | `db/schema.sql:8-12` |
| Indexes | Chỉ implicit index của PK | — |
| Extensions/types | Không phụ thuộc extension | — |

#### `leave_history`

| Property | Giá trị hiện tại | Bằng chứng |
|---|---|---|
| Created by | `db/schema.sql` only | `db/schema.sql:17-23` |
| Columns | `id bigserial PRIMARY KEY`<br>`student_id text NOT NULL`<br>`semester text NOT NULL`<br>`reason text` | `db/schema.sql:18-21` |
| Primary key | `PRIMARY KEY (id)` | `db/schema.sql:18` |
| Foreign keys | `student_id REFERENCES students(student_id) ON DELETE CASCADE` | `db/schema.sql:19` |
| Unique constraints | `UNIQUE (student_id, semester)` | `db/schema.sql:22` |
| Check constraints | Không | — |
| Indexes | Implicit PK index + implicit unique index | — |
| Extensions/types | `bigserial` → sequence `leave_history_id_seq` | `db/schema.sql:18` |

#### `chat_sessions`

| Property | Giá trị hiện tại | Bằng chứng |
|---|---|---|
| Created by | **Hai nơi**: `db/schema.sql` và runtime DDL `PgSessionStore._ensure_table()` | `db/schema.sql:27-33`; `agent/memory.py:99-111` |
| Columns | `session_id text PRIMARY KEY`<br>`user_id text`<br>`turns jsonb NOT NULL DEFAULT '[]'::jsonb`<br>`created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP`<br>`updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP` | `db/schema.sql:28-32`; `memory.py:104-110` |
| Primary key | `PRIMARY KEY (session_id)` | `db/schema.sql:28`; `memory.py:105` |
| Foreign keys | Không | — |
| Unique constraints | Không ngoài PK | — |
| Check constraints | Không | — |
| Indexes | Chỉ implicit index của PK; **không có** index trên `user_id` hay `updated_at` | — |
| Extensions/types | `jsonb`, `timestamptz` (built-in PG types) | — |

Hai định nghĩa `chat_sessions` hiện **giống nhau về cột**, nhưng là hai nguồn DDL độc lập. Cả hai dùng `IF NOT EXISTS`, nên nếu schema đã drift, runtime sẽ im lặng bỏ qua thay vì sửa.

#### `rag_meta`

| Property | Giá trị hiện tại | Bằng chứng |
|---|---|---|
| Created by | Runtime DDL `PgVectorStore._init_schema()` | `pg_store.py:35` |
| Columns | `key text PRIMARY KEY`<br>`value jsonb` | `pg_store.py:35` |
| Primary key | `PRIMARY KEY (key)` | `pg_store.py:35` |
| Foreign keys / unique / check | Không | — |
| Indexes | Chỉ implicit PK index | — |
| Extensions/types | `jsonb`; fingerprint embedding lưu ở key `'index'` (`pg_store.py:113-118`) | — |

#### `rag_parents`

| Property | Giá trị hiện tại | Bằng chứng |
|---|---|---|
| Created by | Runtime DDL `PgVectorStore._init_schema()` | `pg_store.py:36` |
| Columns | `id text PRIMARY KEY`<br>`doc_id text`<br>`title text`<br>`text text`<br>`metadata jsonb` | `pg_store.py:36` |
| Primary key | `PRIMARY KEY (id)` | `pg_store.py:36` |
| Foreign keys | Không có FK từ bảng khác tới `rag_parents`; chính `rag_chunks.parent_id` FK tới bảng này | `pg_store.py:38` |
| Unique / check | Không | — |
| Indexes | Chỉ implicit PK index; **không có** index trên `doc_id` | — |
| Extensions/types | `jsonb` | — |

#### `rag_chunks`

| Property | Giá trị hiện tại | Bằng chứng |
|---|---|---|
| Created by | Runtime DDL `PgVectorStore._init_schema()` | `pg_store.py:37-40` |
| Columns | `id text PRIMARY KEY`<br>`doc_id text`<br>`parent_id text`<br>`body text`<br>`text text`<br>`metadata jsonb`<br>`embedding vector(dim)` — `dim` là runtime constructor/config, **không phải baseline đã xác minh**; baseline dimension hiện `UNKNOWN / NEEDS VERIFICATION` (§2.6)<br>`tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', fts_text)) STORED`<br>`fts_text text` | `pg_store.py:21,37-40`; §2.6 |
| Primary key | `PRIMARY KEY (id)` | `pg_store.py:38` |
| Foreign keys | `parent_id REFERENCES rag_parents(id) ON DELETE CASCADE` | `pg_store.py:38` |
| Unique constraints | Không | — |
| Check constraints | Không | — |
| Indexes | `rag_chunks_tsv ON rag_chunks USING gin (tsv)`<br>`rag_chunks_meta ON rag_chunks USING gin (metadata)`<br>`rag_chunks_hnsw ON rag_chunks USING hnsw (embedding vector_cosine_ops)` **chỉ khi `dim <= 2000`** | `pg_store.py:41-44` |
| Extensions/types | `vector(dim)` từ extension `vector`; `tsvector` generated column; HNSW opclass `vector_cosine_ops` từ pgvector | `pg_store.py:23,27,37-44` |

### 1.3 Extensions và extension-dependent types

| Extension | Nơi cài hiện tại | Dependent objects | Ghi chú |
|---|---|---|---|
| `vector` (pgvector) | `pg_store.py:27` → `CREATE EXTENSION IF NOT EXISTS vector`, chạy với connection autocommit | `rag_chunks.embedding vector(dim)`, index `rag_chunks_hnsw`, opclass `vector_cosine_ops` | Image Compose dùng `pgvector/pgvector:pg16` (`docker-compose.yml:3`, `deploy/docker-compose.prod.yml:7`) nên binary có sẵn; quyền tạo extension của migration role trên target là `UNKNOWN / NEEDS VERIFICATION` (§2.4). |
| HNSW | Không phải extension riêng; là tính năng pgvector | `rag_chunks_hnsw` | Yêu cầu phiên bản pgvector hỗ trợ HNSW; phiên bản thực tế `UNKNOWN / NEEDS VERIFICATION`. |
| Full text search | Built-in | generated column `tsv`, GIN `rag_chunks_tsv`, `to_tsquery('simple', ...)` | Không cần extension ngoài. |

Code default là `EMBEDDING_DIM=768` (`config.py:51,104`), nhưng đây **chỉ là default của runtime**, không phải bằng chứng schema. Giá trị baseline hiện `UNKNOWN / NEEDS VERIFICATION`; phải verify bằng `pg_attribute.atttypmod` trên database/ephemeral target và ghi rõ evidence vào §2.6 trước khi phát hành revision. Không tự chọn `768` chỉ vì config default.

### 1.4 Schema differences và vấn đề cần xử lý trong M1

| # | Khác biệt / vấn đề | Bằng chứng | Hệ quả |
|---|---|---|---|
| D1 | `chat_sessions` được định nghĩa 2 lần | `db/schema.sql:27-33`; `memory.py:104-110` | Hai nguồn DDL; runtime chạy DDL trên mỗi process khởi tạo store. |
| D2 | `rag_meta`, `rag_parents`, `rag_chunks` **không có** DDL bootstrap | `pg_store.py:35-44` | Fresh DB chỉ có `db/schema.sql` sẽ thiếu RAG tables cho tới khi `PgVectorStore` được instantiate. |
| D3 | Extension `vector` chỉ được cài bởi `PgVectorStore` | `pg_store.py:26-28` | Nếu app chỉ dùng student/session PG và chưa dùng RAG PG, extension chưa chắc tồn tại. |
| D4 | Mọi DDL dùng `IF NOT EXISTS` | `schema.sql`, `memory.py:104`, `pg_store.py:27,35-44` | Không sửa drift; bảng/cột/index sai vẫn được giữ im lặng. Đây là lý do không được `stamp` bừa. |
| D5 | Không có migration version table | grep không thấy `alembic_version`/`schema_migrations` | Không biết DB đang ở schema nào; không có upgrade path có review. |
| D6 | `db/schema.sql` chỉ chạy khi volume mới | Compose init mount `docker-compose.yml:14`, prod `:15` | DB cũ không được cập nhật; DB mới do bootstrap user tạo bảng khiến migration role không sở hữu. M1.5 gỡ mount cả dev/prod, Alembic là nguồn duy nhất. |
| D7 | Runtime DDL nằm trong code path application | `memory.py:99-111`, `pg_store.py:26-44` | Nhiều worker có thể race; app role cần quyền DDL nếu code giữ nguyên — vi phạm least privilege. |
| D8 | `rag_chunks_hnsw` tên cố định, phụ thuộc dim lúc chạy | `pg_store.py:43-44` | Revision baseline không được plan theo runtime `EMBEDDING_DIM`; dimension phải là literal đã verify. Dim khác baseline là drift/needs repair; embedding profile đa chiều thuộc M5/M6. |
| D9 | Không có index trên `doc_id`, `user_id`, `updated_at` | inventory §1.2 | Ổn cho M1 baseline; M2/M3 sẽ thêm index có migration review. |
| D10 | `db/readonly_role.sql` chứa password placeholder trong source | `db/readonly_role.sql:5` | Không được dùng nguyên vẹn; M1 thiết kế role provisioning qua secret, không commit credential. |
| D11 | Test fixtures dùng `DROP TABLE ... CASCADE` | `test_students_db.py:34`, `test_pgvector.py:18`, `test_sessions.py:69` | Chỉ chạy trên ephemeral DB; không phải nguồn schema và không được chạy trên DB shared. |

---

## 2. Alembic architecture

### 2.1 Directory structure đề xuất

```text
alembic.ini
db/migrations/
  env.py
  script.py.mako
  README.md                       # runbook: fresh / adopt / drifted / backup
  versions/
    0001_baseline_schema.py
    0002_runtime_privileges.py
  schema_expectations.py          # expected columns/types/indexes for preflight
scripts/
  check_pg_schema.py              # read-only inspection, emits drift report
  backup_pg.sh | backup_pg.ps1
  restore_pg.sh | restore_pg.ps1
```

`db/migrations/` nằm cạnh `db/schema.sql` để dễ audit, nhưng `script_location` trỏ tuyệt đối/tương đối rõ ràng trong `alembic.ini`. Không đặt migration file vào `src/agentic_rag/` vì migration là deployment artifact, không phải runtime package.

### 2.2 `alembic.ini` design

```ini
[alembic]
script_location = db/migrations
prepend_sys_path = src
file_template = %%(rev)s_%%(slug)s
# Không khai báo sqlalchemy.url ở đây.
```

Nguyên tắc:

- **Không** ghi DSN/password vào `alembic.ini`. Không dùng interpolation kiểu `%(DATABASE_URL)s` trong file được commit vì dễ bị tool log/gửi lên CI artifact.
- `env.py` sẽ gọi `config.set_main_option("sqlalchemy.url", url)` lúc runtime từ biến môi trường.
- Logging Alembic dùng mức thông thường; **không** bật `echo=True`, không log URL, không log params chứa dữ liệu.
- `file_template` dùng revision ID do con người đặt (§2.5), không random slug dài.

### 2.3 `env.py` design

Flow đề xuất:

1. Đọc `MIGRATION_DSN` từ environment/secret store. Fail-fast nếu thiếu. Không fallback ngầm sang `DATABASE_URL` của app ở production, vì app role không được phép DDL. Có thể cho phép fallback ở dev chỉ khi có flag rõ ràng `ALLOW_DEV_DSN_FALLBACK=1`.
2. Parse URL bằng `sqlalchemy.engine.make_url`; với log chỉ dùng `url.set(password="***").render_as_string(hide_password=True)` hoặc chỉ host/db name. Không in DSN thật.
3. Tạo `sqlalchemy.create_engine(url, future=True, pool_pre_ping=True, isolation_level="AUTOCOMMIT"?)`: **không** dùng autocommit cho migration thông thường. Dùng `engine.begin()` để PostgreSQL transaction bao quanh revision. Ngoại lệ `CREATE INDEX CONCURRENTLY` cần `autocommit_block()` nhưng M1 không dùng concurrent index.
4. `context.configure(connection=connection, target_metadata=target_metadata, compare_type=False, transaction_per_migration=False)`.
5. `target_metadata` trong M1 là `None` (hoặc `MetaData()` rỗng). Không autogenerate revision. Mọi DDL được viết tay trong revision để kiểm soát extension, generated column và pgvector type.
6. Offline mode (`--sql`): yêu cầu DSN không có password hoặc URL placeholder; script sinh SQL thuần, không nhúng credential. Không dùng offline mode như cơ chế production mặc định.

Về SQLAlchemy metadata strategy:

- Alembic cần SQLAlchemy engine để chạy; do đó implementation milestone sẽ thêm `alembic` và `SQLAlchemy` vào optional dependency group `migrate`. Hiện `pyproject.toml:16` chỉ có `psycopg[binary]` và `pgvector`; chưa có Alembic/SQLAlchemy/pool.
- Không định nghĩa ORM model/class trong M1. Nếu sau này bật autogenerate để đối chiếu, cần model hóa `vector(dim)` bằng pgvector SQLAlchemy type và generated/tsvector columns; autogenerate **không** thay thế review tay.
- Drift checker dùng SQLAlchemy `Inspector` ở chế độ read-only; không dùng ORM session cho dữ liệu nghiệp vụ.

### 2.4 pgvector extension handling

Có hai trường hợp rõ ràng, phải chọn theo target và ghi kết quả vào runbook trước khi chạy `0001_baseline_schema`:

| Trường hợp | Điều kiện đã verify | Hành vi migration | Kết quả |
|---|---|---|---|
| **A — `campusops_migrator` có quyền cài extension** | Đã thử thành công trên DB ephemeral cùng target bằng đúng `MIGRATION_DSN` | **Migration được phép thực hiện**: baseline có thể chạy `CREATE EXTENSION IF NOT EXISTS vector`, sau đó tạo các object còn lại. Nếu extension đã tồn tại thì chỉ verify version. | Extension sẵn sàng cho DDL tiếp theo. |
| **B — `campusops_migrator` không có quyền cài extension** | DBA/operator đã pre-provision `vector` out-of-band trước migration | Migration **không được cài extension**; chỉ kiểm tra `pg_extension` có row `vector` và version khớp expectation rồi tiếp tục schema/DDL khác. Nếu extension thiếu hoặc sai version → fail rõ ràng, không tự thử quyền cao hơn. | Không dùng `MIGRATION_DSN` cho `CREATE EXTENSION`. |

Nguyên tắc:

- **Không** suy luận `GRANT CREATE ON DATABASE` hoặc `GRANT CREATE ON SCHEMA public` đồng nghĩa với quyền `CREATE EXTENSION`. Đây là hai mặt phẳng quyền khác nhau; trusted flag, extension ownership và chính sách cluster/managed PG có thể áp dụng. `UNKNOWN / NEEDS VERIFICATION` cho mọi môi trường chưa test thực tế.
- Không cấp `SUPERUSER` cho `campusops_app` hay `campusops_migrator`, cũng không nâng service nào lên `SUPERUSER` thường trực chỉ để cài extension. Ở Trường hợp B, quyền cao (nếu cần) chỉ tồn tại trong phiên DBA/operator có audit.
- Chế độ A/B là quyết định deployment đã verify, không phải env var để migration tự đoán quyền lúc chạy. Nếu chưa có bằng chứng test thì mặc định xử lý theo **Trường hợp B** và dừng migrate cho tới khi DBA/operator pre-provision.
- App role và import role không cài extension; chúng chỉ cần type adapter `pgvector` phía client và `USAGE` schema.
- Extension có thể đã tồn tại ở DB `EMPTY` do Trường hợp B pre-provision; điều đó **không** làm DB thành `EXACT`. Ngược lại, DB đã có baseline schema mà thiếu extension `vector` là `DRIFT`.
- `downgrade()` baseline không `DROP EXTENSION`; extension có thể được object khác dùng. Rollback production là restore backup đã verify.
- `register_vector()` chỉ đăng ký adapter Python trên connection; nó **không** cài extension và không thay thế restore drill.

Test bắt buộc trên đúng PostgreSQL/pgvector target (ephemeral, không phải shared) trước khi chọn trường hợp:

1. `SELECT name, default_version, trusted FROM pg_available_extensions WHERE name = 'vector';` — xác nhận binary/version có sẵn và có hỗ trợ HNSW.
2. Trong DB ephemeral, thử `CREATE EXTENSION IF NOT EXISTS vector` bằng đúng DSN của migration role. Nếu thành công → chọn **Trường hợp A**. Nếu fail → chọn **Trường hợp B**, dừng migrate cho tới khi DBA/operator hoàn tất pre-provision.
3. Sau pre-provision ở Trường hợp B, verify `SELECT extversion FROM pg_extension WHERE extname = 'vector';` khớp manifest/backup và migration path chỉ thực hiện bước kiểm tra.
4. Nếu chọn Trường hợp A, lưu bằng chứng test vào runbook; không cho phép migration đoán quyền rồi fail giữa deploy.
5. Với cả hai trường hợp, preflight sau provisioning phải xác nhận extension tồn tại và version đúng trước khi baseline được coi là `EXACT`.

### 2.5 Revision IDs và quy ước

- Dùng ID cố định, dễ đọc: `0001_baseline_schema`, `0002_runtime_privileges`.
- Tạo revision bằng `alembic revision --rev-id 0001_baseline_schema -m "baseline schema"`, không để Alembic sinh hash random.
- Mỗi revision có `upgrade()` và `downgrade()` được review. Với baseline adoption, `downgrade()` phải **raise lỗi có thông báo rõ ràng** (ví dụ `RuntimeError("baseline downgrade is prohibited; use verified backup/restore")`), không được no-op: no-op sẽ lùi `alembic_version` trong khi schema vẫn giữ nguyên. Rollback data là restore backup đã verify.
- Revision đã phát hành là deterministic: không đọc `os.getenv`, không import config runtime, không nhận tham số environment làm input DDL. Mọi literal (đặc biệt embedding dimension) được cố định trong file revision và chỉ thay bằng revision mới có review.
- Mỗi revision chỉ làm một nhóm thay đổi liên quan. Expansion → backfill → contraction tách revision, không gộp drop/destroy vào revision tạo cột.
- Kiểm tra `alembic heads` luôn trả về **một head**. Nếu có nhánh song song, dùng `alembic merge` có review, không tự ý sửa `down_revision` đã publish.
- Ghi revision ID vào deployment log/backup manifest (`captured_revision = alembic current`).

### 2.6 Baseline revision `0001_baseline_schema` — thiết kế chi tiết

**Trạng thái dimension hiện tại: `UNKNOWN / NEEDS VERIFICATION`.** Chưa có bằng chứng thực tế rằng database target dùng 768 hay chiều khác; `EMBEDDING_DIM=768` trong config chỉ là default runtime. Do đó revision `0001_baseline_schema` **chưa được phép phát hành**. Trước M1.1 phải verify dimension từ target/ephemeral bằng `pg_attribute.atttypmod` và ghi evidence (ngày, DSN đã che, giá trị, lệnh verify) vào runbook. Sau khi verify, revision chứa literal cố định:

```python
BASELINE_EMBEDDING_DIM = <verified integer>   #vd 768 CHỈ khi đã có evidence
```

Không đọc `EMBEDDING_DIM`, `os.getenv`, config object hay bất kỳ input runtime nào trong revision. Revision đã phát hành không đổi kết quả theo môi trường; muốn đổi dimension phải viết revision mới.

`upgrade()`:

- Extension: xử lý theo §2.4 — Trường hợp A do migration có quyền tạo; Trường hợp B do DBA/operator pre-provision và migration chỉ verify `pg_extension`/version. Không đoán quyền lúc chạy.
- Tạo 6 bảng với đúng cột/type/constraints như §1.2, dùng `CREATE TABLE IF NOT EXISTS`.
- `rag_chunks.embedding` dùng `vector(BASELINE_EMBEDDING_DIM)` — literal đã verify ở trên.
- Tạo 3 index hiện có, dùng `CREATE INDEX IF NOT EXISTS`:
  - `rag_chunks_tsv` GIN(`tsv`)
  - `rag_chunks_meta` GIN(`metadata`)
  - `rag_chunks_hnsw` HNSW(`embedding vector_cosine_ops`) **chỉ khi** `BASELINE_EMBEDDING_DIM <= 2000`; nếu dimension verified lớn hơn 2000 thì dừng và thiết kế index thay thế ở revision riêng, không branch theo env lúc chạy.
- Không `ALTER` bảng đã tồn tại. Không `DROP`. Không thêm cột mới. Không gọi `db/schema.sql` từ runtime.

Fresh DB sau cutover được tạo **bởi Alembic** với `MIGRATION_DSN` của `campusops_migrator`: 6 bảng, sequence, 3 index và `alembic_version` do migration role tạo và sở hữu. Extension `vector` được xử lý theo §2.4 — Trường hợp A do migration tạo; Trường hợp B do DBA/operator pre-provision trước đó và migration chỉ verify, không giả định extension thuộc migrator. Không có bước initdb tạo bảng bằng bootstrap user. Owner mong đợi của schema `public` được xác minh riêng trong runbook (ví dụ `pg_database_owner` trên PG16 với migrator có quyền CREATE, hoặc `campusops_migrator` nếu DBA chủ động gán); preflight không tự giả định (§2.8).

`downgrade()`:

```python
raise RuntimeError(
    "baseline downgrade is prohibited; use verified backup/restore"
)
```

Không được no-op. Alembic chạy `downgrade` trong transaction; exception làm transaction rollback, nên `alembic_version` không bị lùi trong khi schema vẫn đứng yên. Không tự động reverse baseline có data. Production rollback luôn là restore backup đã verify theo §5.

**Database hiện hữu có dimension khác baseline**: preflight trả `DRIFT`. Không `stamp`, không `upgrade từ base`, không dùng `IF NOT EXISTS` để hợp thức hoá. Quy trình: backup → viết revision repair riêng (ALTER type/re-embed/backfill/index mới, có review) → chạy trên ephemeral → đối chiếu row counts/checksum + smoke query → mới `stamp`/đánh dấu baseline mới. Nếu không repair được thì dừng cutover; giữ flag runtime cũ. `UNKNOWN / NEEDS VERIFICATION` cho chiều thực tế của mọi DB chưa inspect.

### 2.7 Preflight gate bắt buộc trước `upgrade` / `stamp`

Mọi lệnh `alembic upgrade` hoặc `alembic stamp` — kể cả trong migrate service và restore drill — phải chạy `scripts/check_pg_schema.py` trước. Preflight là **read-only**: không `CREATE`/`ALTER`/`DROP`/`GRANT`/`REVOKE`/`ALTER OWNER`, không đọc data rows nhạy cảm, không in DSN. Output phải là **một và chỉ một** trong năm trạng thái sau:

| Status | Định nghĩa | Hành động được phép |
|---|---|---|
| `EMPTY` | Database **chưa có baseline schema**: không có 6 bảng baseline, `leave_history_id_seq`, 3 index baseline hay `alembic_version`. Extension `vector` có thể đã tồn tại do pre-provision Trường hợp B và vẫn là `EMPTY`. | `alembic upgrade head` từ `base`. Alembic/migrator tạo các object baseline còn lại; chạy lại preflight để xác nhận `EXACT`. |
| `EXACT` | Schema **và ownership đều khớp**, đồng thời `alembic_version` tồn tại với đúng một revision ID hợp lệ, đã biết và tương thích với schema expectation. | `alembic upgrade head` nếu revision còn phía sau head. Không cần `stamp`. |
| `ADOPT_REQUIRED` | Schema **và ownership đều khớp**, nhưng **chưa có `alembic_version`**. Không được gộp với `EXACT`. | Gate tự động dừng. Chỉ operator được phép `stamp` sau audit; chạy lại preflight để xác nhận `EXACT` trước `upgrade`. Compose mặc định **không tự stamp**. |
| `DRIFT` | **Schema không khớp expectation**: bảng/cột/type/dimension/constraint/index/extension sai hoặc thiếu. Revision metadata unknown/đa row cũng là `DRIFT` vì không chứng minh được schema đang khớp revision nào. | Dừng. Không `stamp`, không `upgrade`. Cần backup + repair revision riêng. |
| `OWNERSHIP_MISMATCH` | Schema khớp nhưng owner của `public`, một trong 6 bảng, sequence, 3 index baseline hoặc `alembic_version` (nếu có) không khớp expected. | Dừng. Không `stamp`, không `upgrade`. Yêu cầu operator/DBA reconcile ownership riêng có backup và xác nhận. |

Thứ tự đánh giá để trạng thái không chồng chéo: `EMPTY` → `DRIFT` → `OWNERSHIP_MISMATCH` → `ADOPT_REQUIRED` → `EXACT`. Nếu schema và ownership cùng sai, báo `DRIFT` kèm ownership diff; sau khi repair schema phải chạy lại preflight để phân loại ownership. Sự hiện diện của `alembic_version` **không tự động** tạo ra `EXACT`: schema, ownership và revision đều phải khớp.

Các đường đi tương ứng:

| Đường đi | Commands (design) | Điều kiện | Kết quả |
|---|---|---|---|
| **Fresh DB từ migrations** | preflight → `EMPTY` → `alembic upgrade head` → preflight lại | Không baseline object, không version table; không mount init script. Extension có thể đã được pre-provision ở Trường hợp B. | `0001` tạo các object còn lại + `alembic_version`; `0002` grant; preflight cuối là `EXACT`, owner baseline = migrator. |
| **Existing DB đã có revision hợp lệ** | preflight → `EXACT` → `alembic upgrade head` | Schema, ownership và revision ID khớp expectation | Không `stamp`; chỉ áp dụng revision phía sau current. |
| **Adopt existing DB bằng `stamp`** | preflight → `ADOPT_REQUIRED` → operator audit/written approval → `alembic stamp 0001_baseline_schema` → preflight lại → `EXACT` → `alembic upgrade head` | Schema/ownership khớp nhưng chưa có `alembic_version` | `stamp` chỉ ghi metadata vào `alembic_version`; không đổi schema/data. Audit record phải ghi operator, nguồn DB, trạng thái `ADOPT_REQUIRED` và revision được stamp. |
| **Existing/restored DB có drift hoặc sai owner** | preflight → `DRIFT` hoặc `OWNERSHIP_MISMATCH` → dừng | Bất kỳ khác biệt schema hoặc ownership | `DRIFT`: backup + repair revision có review. `OWNERSHIP_MISMATCH`: backup + operator/DBA `ALTER ... OWNER TO` riêng, có xác nhận. Chạy lại preflight trước khi tiếp tục. |

`CREATE TABLE IF NOT EXISTS` **không** được dùng làm lý do bỏ qua preflight: nó tạo table thiếu nhưng không sửa table sai, không sửa dimension, không sửa index và không sửa owner. `alembic stamp` là metadata operation, không phải schema reconciliation. Không tự động `ALTER OWNER` trong preflight, và không tự động `stamp` ngay cả khi trạng thái là `ADOPT_REQUIRED`.

### 2.8 Preflight inspection design

`scripts/check_pg_schema.py` (read-only) nên kiểm tra:

- Extension `vector`: tồn tại, version, opclass HNSW có dùng được không.
- Sáu bảng baseline: cột, `data_type`, `udt_name`, nullable, default, type modifiers.
- PK, FK, unique, check constraints của từng bảng.
- Tên/định nghĩa 3 index baseline `rag_chunks_tsv`, `rag_chunks_meta`, `rag_chunks_hnsw` và opclass.
- Chiều thực tế `rag_chunks.embedding` qua `pg_attribute.atttypmod`, so với `BASELINE_EMBEDDING_DIM`.
- Sequence `leave_history_id_seq` và quan hệ `OWNED BY` với `students.id`.
- `alembic_version`: có/không; nếu có thì kiểm tra số row, revision ID có trong lịch sử migration và có tương thích với schema expectation không.
- **Ownership** của: schema `public`, 6 bảng baseline, sequence, 3 index baseline, `alembic_version` nếu tồn tại. Expected owner của `public` lấy từ runbook đã verify; expected owner của mọi object baseline do Alembic tạo là `campusops_migrator`. Existing DB adoption **không** được mặc định ownership đúng chỉ vì schema khớp; restored DB phải khớp quy trình §5.2.
- Phân biệt `EMPTY` và `ADOPT_REQUIRED`: thiếu `alembic_version` **không đủ** để kết luận `ADOPT_REQUIRED`. Nếu cũng thiếu baseline schema thì là `EMPTY`; chỉ khi schema và ownership đã khớp hoàn toàn thì mới là `ADOPT_REQUIRED`.
- Output: một trong `EMPTY | EXACT | ADOPT_REQUIRED | DRIFT | OWNERSHIP_MISMATCH`, kèm diff cụ thể. Exit code: `EMPTY` và `EXACT` → `0`; `ADOPT_REQUIRED`, `DRIFT`, `OWNERSHIP_MISMATCH` → non-zero riêng để chặn automate. Không in DSN, không in data rows nhạy cảm.
- Preflight không tự sửa database. Reconcile ownership là bước operator/DBA riêng: backup → xác nhận bằng written change record → `ALTER ... OWNER TO` → chạy lại preflight → mới được `stamp`/`upgrade`. Với `ADOPT_REQUIRED`, `stamp` chỉ được thực hiện sau operator audit; preflight phải chạy lại và trả `EXACT` trước `upgrade`.

---

## 3. Database roles và privileges

### 3.1 Role model

Tên role dưới đây là **identifier thiết kế**, không phải credential. Password/DSN không được commit; deployment cung cấp qua secret manager/env.

| Role | Mục đích | Login | Quyền tối thiểu | Không được có |
|---|---|---|---|---|
| `campusops_migrator` | Migration/owner role, dùng bởi one-shot `migrate` service và làm restore role | Có, nhưng chỉ secret của migration job/restore job | `CONNECT`; `CREATE` database/schema để tạo object; `USAGE` + `CREATE ON SCHEMA public`; owns tables/sequences/indexes/`alembic_version`; `GRANT` privileges. Trường hợp A: được `CREATE EXTENSION vector` sau khi verify quyền. Trường hợp B: không cài extension; chỉ verify extension do DBA/operator pre-provision (§2.4) | `SUPERUSER` thường trực, `CREATEDB`, `CREATEROLE`, `BYPASSRLS`, không dùng làm DSN runtime/import; `GRANT CREATE` database/schema **không** được coi là quyền `CREATE EXTENSION` |
| `campusops_app` | Runtime API/CLI role | Có | `CONNECT`; `USAGE ON SCHEMA public`; DML tối thiểu theo bảng (§3.2); `USAGE, SELECT ON SEQUENCE leave_history_id_seq`; `SELECT ON alembic_version` nếu `/health` cần expose version | Không `CREATE`, không DDL, không `CREATE EXTENSION`, không `SUPERUSER`, không `BYPASSRLS`, không dùng để restore |
| `campusops_importer` | Bootstrap/import một lần cho `load_students_to_pg()` | Có, secret riêng | `CONNECT`; `USAGE`; `SELECT, INSERT, UPDATE ON students`; `SELECT, INSERT, DELETE ON leave_history`; `USAGE, SELECT ON leave_history_id_seq` | Không DDL, không đọc `db/schema.sql` để tạo bảng, không dùng migration role, không session/RAG, không superuser |
| `campusops_reader` (optional) | Read-only cho `STUDENTS_DATABASE_URL` | Có | `CONNECT`; `USAGE ON SCHEMA public`; `SELECT ON students, leave_history` | Không INSERT/UPDATE/DELETE, không DDL, không chạy loader, không truy cập session/RAG nếu không cần |
| `PUBLIC` | Mặc định | — | Nên xem xét `REVOKE CREATE ON SCHEMA public FROM PUBLIC` sau khi xác minh cluster | Không cấp DDL cho PUBLIC |

**Ownership expectation:** mọi object baseline do Alembic tạo (6 bảng, sequence, 3 index, `alembic_version`) thuộc `campusops_migrator`. Owner của schema `public` phải được verify trong runbook; không giả định theo tên role. Fresh DB, existing DB adoption và restored DB đều phải so chi tiết này ở preflight (§2.8): fresh/restore phải khớp migrator, existing adoption không được coi là đúng chỉ vì schema khớp.

Việc `load_students_to_pg()` có được dùng trong production hay chỉ dev là `UNKNOWN / NEEDS VERIFICATION`. Dù vậy, design vẫn tách role để loader không bao giờ mượn DSN của migrator. Mọi identifier lấy từ environment phải đi qua quy định quote an toàn ở §3.2.3.

### 3.2 DML grants tối thiểu cho `campusops_app`

| Table | Privileges | Lý do |
|---|---|---|
| `students` | `SELECT` | Tool `get_student_record` chỉ đọc (`students.py:29-47`). |
| `leave_history` | `SELECT` | Đọc lịch sử bảo lưu cùng hồ sơ. |
| `chat_sessions` | `SELECT, INSERT, UPDATE` (`DELETE` chỉ khi có requirement xoá session) | `PgSessionStore.save/get` (`memory.py:113-150`) dùng upsert; không có flow xoá hiện tại. |
| `rag_meta` | `SELECT, INSERT, UPDATE` | Fingerprint index (`pg_store.py:113-118`). |
| `rag_parents` | `SELECT, INSERT, UPDATE, DELETE` | Ingest `delete_doc` + `add` (`pg_store.py:60-73`). |
| `rag_chunks` | `SELECT, INSERT, UPDATE, DELETE` | Ingest/delete doc, dense/sparse search. Nếu tách ingest role, API role chỉ cần `SELECT`. |
| `leave_history_id_seq` | `USAGE, SELECT` | Cần cho `bigserial` insert. |

`0002_runtime_privileges` sẽ chứa các `GRANT` này cho `campusops_app`. Role/schema names lấy từ env là **SQL identifier**, phải validate và quote theo §3.2.3; **không** inject password qua migration. Nếu role chưa tồn tại, migration fail rõ ràng; runbook tạo role trước bằng secret store.

#### 3.2.1 Import/bootstrap role

`load_students_to_pg()` hiện vừa đọc `db/schema.sql` vừa upsert (`students.py:58-76`). Sau M1.1/M1.4:

- Hàm không được tự tạo schema; schema phải do Alembic quản lý. Nếu bảng chưa tồn tại → fail rõ ràng, không fallback DDL.
- Hàm nhận `IMPORT_DSN` trỏ tới `campusops_importer` (secret riêng), không nhận `MIGRATION_DSN`.
- Quyền importer là tối thiểu như bảng §3.1: `SELECT/INSERT/UPDATE students`, `SELECT/INSERT/DELETE leave_history`, `USAGE/SELECT` sequence. Không cần `CREATE`, không cần `ALTER`, không cần RAG/session.
- `campusops_app` vẫn chỉ `SELECT` trên student data; `campusops_reader` chỉ `SELECT` qua `STUDENTS_DATABASE_URL`. Không dùng reader chạy loader.
- Nếu quyết định production vẫn chạy loader như một job riêng hay chỉ dùng dev là `UNKNOWN / NEEDS VERIFICATION`; runbook phải ghi rõ trước cutover.

#### 3.2.2 Future privileges

Mọi migration sau này tạo bảng nghiệp vụ mới (`pending_actions`, `audit_logs`, `documents`, `chat_turns`, ...) phải:

- cấp đúng quyền cho `campusops_app` (và `campusops_importer`/reader nếu có) **trong chính revision đó**, hoặc
- trong một revision privilege riêng, được review cùng revision tạo bảng.

Không dùng `GRANT ALL ON ALL TABLES`, không dùng `ALTER DEFAULT PRIVILEGES ... GRANT ALL` cho mọi bảng tương lai, không để bảng mới rơi vào trạng thái app role không truy cập được hoặc truy cập quá rộng. Mỗi exception phải được ghi trong acceptance criteria của revision.

#### 3.2.3 SQL identifier quoting cho giá trị từ environment

Mọi role/schema identifier nhận từ environment (ví dụ `MIGRATION_ROLE`, `APP_ROLE`, `READER_ROLE`, schema name) là **SQL identifier**, không phải SQL value:

- Validate trước khi dùng: whitelist ký tự `^[A-Za-z_][A-Za-z0-9_]*$`, độ dài tối đa, không chứa ký tự điều khiển; reject giá trị ngoài whitelist.
- Quote bằng API an toàn: `psycopg.sql.Identifier(...)`/`psycopg.sql.SQL(...).format(...)` hoặc SQLAlchemy `dialect.identifier_preparer.quote_identifier(...)`. Với Alembic DDL, compose SQL đã quote rồi mới truyền vào `op.execute()`.
- Không nối trực tiếp identifier vào chuỗi SQL: cấm f-string kiểu `f'GRANT SELECT ON {table} TO {role}'`, cấm `+`, cấm `.format()` với raw string cho identifier.
- Phân biệt rõ với **value/parameter**: giá trị dữ liệu (`student_id`, filter, config value dạng value) luôn dùng bound parameter `%s`/`:param`, không quote như identifier và không nhúng chuỗi.
- Không dùng chung một helper cho identifier và value. Test phải chứng minh identifier có chứa ký tự lạ bị reject trước khi SQL được tạo; log không in raw identifier từ secret store.

### 3.3 Extension installation

- Chọn một trong hai trường hợp đã phân biệt tại §2.4: **A** — `campusops_migrator` có quyền và migration được phép cài `vector`; **B** — migration role không có quyền, DBA/operator cài trước và migration chỉ kiểm tra extension. `GRANT CREATE` trên database/schema **không** được coi là bằng chứng đủ cho `CREATE EXTENSION`.
- Không cấp `SUPERUSER` cho `campusops_app` hay `campusops_migrator`, cũng không nâng API/migrate/import/reader service lên `SUPERUSER` thường trực chỉ để cài extension. Quyền cao (nếu cần) chỉ tồn tại trong phiên DBA/operator có audit.
- App/import/reader role không cài extension; chúng chỉ cần adapter client và `USAGE` schema.
- Không lưu password của bất kỳ role nào trong `db/*.sql`, Alembic revision, Compose hay repo docs. File `db/readonly_role.sql:5` hiện có placeholder `'doi-mat-khau-nay'`; M1 implementation phải thay bằng quy trình tạo role qua secret, không copy placeholder vào production.
- Test bắt buộc trên PostgreSQL/pgvector target được liệt kê ở §2.4; không đánh dấu M1.1 pass nếu chạy xong test đó.

---

## 4. Connection management

### 4.1 Current direct `psycopg.connect()` usage

| Source | Pattern | Vấn đề |
|---|---|---|
| `src/agentic_rag/students.py:32` | Mỗi `PgStudentRepo.get()` mở connection ngắn | Không có pool; hai SELECT (`students`, `leave_history`) ở chế độ READ COMMITTED mặc định không đảm bảo một snapshot nhất quán. |
| `src/agentic_rag/students.py:63` | `load_students_to_pg()` mở một connection/transaction cho toàn bộ import | Tốt về transaction, nhưng chạy DDL `db/schema.sql` và dùng DSN truyền trực tiếp từ CLI. |
| `src/agentic_rag/agent/memory.py:102,116,129` | `_ensure_table`, `save`, `get` mỗi lần connect | Runtime DDL; không pool; `save` overwrite `turns`. |
| `src/agentic_rag/retrieval/pg_store.py:26` | Boot connection autocommit để `CREATE EXTENSION` | Runtime DDL/autocommit. |
| `src/agentic_rag/retrieval/pg_store.py:29-30` | **Một connection autocommit duy nhất** lưu trong `self.conn` | Không an toàn khi dùng đồng thời trong threadpool API; mọi operation chia sẻ transaction/autocommit state; `register_vector` chỉ đăng ký cho connection này. |
| tests (`test_students_db.py:33,49,74,112`, `test_pgvector.py:17`, `test_sessions.py:68`) | `psycopg.connect(..., autocommit=True)` | Ổn cho test setup ephemeral; không phải runtime pattern. |

### 4.2 Pool strategy đề xuất

- Dùng `psycopg_pool.ConnectionPool` (sync) vì endpoint `/chat` hiện là sync FastAPI/threadpool. Implementation sẽ thêm `psycopg[pool]` vào `pg`/`migrate` extras. Không cài đặt trong task design này.
- Pool được tạo **một lần cho mỗi process**, không phải tại module import:
  - FastAPI: tạo/mở trong lifespan (`asynccontextmanager`), lưu trên `app.state`, đóng khi shutdown.
  - CLI: tạo trong `main()`, đóng trong `finally`.
  - Test: fixture tạo pool tới ephemeral DSN hoặc inject fake pool.
- Config env đề xuất (không đặt giá trị thật trong repo):
  - `APP_DATABASE_URL` — DSN của runtime role.
  - `DB_POOL_MIN_SIZE`, `DB_POOL_MAX_SIZE`, `DB_POOL_TIMEOUT_S`, `DB_STATEMENT_TIMEOUT_MS`, `DB_LOCK_TIMEOUT_MS`, `DB_IDLE_IN_TX_TIMEOUT_S`.
  - Công thức: `DB_POOL_MAX_SIZE * uvicorn_workers + migrate/backup/test headroom < DB max_connections`.
- `open(wait=True)` khi khởi động; nếu DB chưa sẵn hoặc migration chưa xong thì fail-fast theo startup order.
- `register_vector(conn)` trong `configure` callback của pool để **mọi** connection đều hiểu type `vector`; không đăng ký một lần cho connection dùng chung.
- Không bao giờ lưu `conn` làm attribute dài hạn của repository/store. Repository nhận pool hoặc connection factory; mỗi method checkout/return trong `with`.

### 4.3 Transaction boundaries

| Operation | Boundary đề xuất |
|---|---|
| `PgStudentRepo.get()` | Một `with pool.connection() as conn:`; `with conn.transaction():` cho cả 2 SELECT để rõ ràng; nếu cần snapshot nhất quán, dùng isolation `REPEATABLE READ` cho read model. |
| `PgSessionStore.save()` | Một transaction cho upsert `chat_sessions`; M3 sẽ thay bằng append `chat_turns` + optimistic version. |
| `PgStudentRepo` loader | Một transaction cho toàn batch; quấn validate/upsert; **không** chạy DDL trong transaction runtime nữa. |
| `PgVectorStore.ingest_text()` | `delete_doc(doc_id)` + `add(...)` trong **một** transaction (`pipeline.py:64-65`, `pg_store.py:71-73` hiện tách do autocommit). |
| Search/retrieve | Read-only transaction ngắn; release connection trước khi rerank/LLM. |
| `/chat` streaming | Fetch dữ liệu cần thiết xong thì trả connection về pool; **không giữ connection trong lúc sinh token LLM**. |
| Pending/approval (M4) | `INSERT ... ON CONFLICT`, `DELETE ... RETURNING` trong transaction; side-effect + audit event cùng transaction. |
| Migrations | Dùng engine/connection riêng của Alembic, không dùng app pool. |

Ngoài ra, đặt `SET LOCAL statement_timeout`, `lock_timeout`, `idle_in_transaction_session_timeout` cho transaction runtime; retry có kiểm soát cho `40001`/`40P01` serialization/deadlock chỉ ở nơi an toàn (không retry side-effect tool).

### 4.4 Runtime connection ownership

- `app.py` hiện có module-level `_engine`, `_sessions`, `_rate_limiter`, `_pending` (`app.py:61-64`). M1 implementation nên chuyến các resource có DB sang lifecycle-owned state, không tạo pool lúc import module.
- `factory.build_app()` nhận pool hoặc pool factory thay vì chỉ DSN; `PgSessionStore`, `PgStudentRepo`, `PgVectorStore` cùng dùng một pool.
- Memory/JSON backends vẫn chạy không cần pool; unit suite với `PG_TEST_DSN=""` không bị ảnh hưởng.
- Test concurrency phải chứng minh hai request cùng lấy hai connection khác nhau từ pool, không cùng `self.conn`.

---

## 5. Backup và restore

Design dưới đây là runbook đề xuất. **Không lệnh nào được thực hiện trong task này.**

### 5.1 Pre-migration backup

Đặt DSN vào environment bởi secret manager; script không echo giá trị.

```bash
export BACKUP_DSN="$MIGRATION_DSN"      # set bởi secret manager, không print
export BACKUP_DIR="/secure/backups/agentic_rag_$(date -u +%Y%m%dT%H%M%SZ)"
export BACKUP_FILE="$BACKUP_DIR/database.dump"

pg_dump --dbname="$BACKUP_DSN" \
  --format=custom \
  --no-owner \
  --no-acl \
  --file="$BACKUP_FILE"

pg_restore --list "$BACKUP_FILE" > "$BACKUP_DIR/pg_restore_list.txt"
sha256sum "$BACKUP_FILE" > "$BACKUP_DIR/database.dump.sha256"

# Metadata đưa vào manifest; không echo DSN, không dùng set -x/--echo-all.
psql --dbname="$BACKUP_DSN" -Atc "SELECT version();" > "$BACKUP_DIR/postgresql_version.txt"
psql --dbname="$BACKUP_DSN" -Atc \
  "SELECT extversion FROM pg_extension WHERE extname = 'vector';" > "$BACKUP_DIR/pgvector_version.txt"
psql --dbname="$BACKUP_DSN" -Atc \
  "SELECT atttypmod FROM pg_attribute WHERE attrelid = 'rag_chunks'::regclass AND attname = 'embedding';" \
  > "$BACKUP_DIR/embedding_typmod.txt"
MIGRATION_DSN="$BACKUP_DSN" alembic current > "$BACKUP_DIR/alembic_revision.txt"
```

- Format: **custom (`-Fc`)** để restore chọn lọc, list manifest và nén.
- `--no-owner --no-acl`: tránh phụ thuộc role/owner khi restore sang DB khác; role được tạo riêng theo §3.
- `--single-transaction` không dùng mặc định với custom dump khi restore parallel; backup itself không cần.
- Backup manifest (`manifest.json`) phải gồm: timestamp UTC; reason (`pre-migration`/`manual`); source host/db **không password**; pg_dump version; sha256 của dump; `pg_restore --list` path; **PostgreSQL version**; **pgvector version**; **embedding dimension** (từ typmod đã decode, hoặc `UNKNOWN / BLOCKED` nếu chưa verify); **Alembic revision** (`NONE` nếu chưa có bảng version); và **ownership/privilege restoration procedure version**, ví dụ `restore_ownership_privileges_v1`.
- Nếu embedding dimension hoặc Alembic revision là `UNKNOWN`/`NONE`, manifest vẫn được ghi nhưng restore drill chỉ PASS sau khi xử lý theo §2.7/§5.2; không tự coi là OK.
- Dừng migration nếu backup fail hoặc manifest/checksum không tồn tại. Không chiếu `BACKUP_DSN` ra log.

### 5.2 Isolated restore drill

Design dưới đây là runbook đề xuất; **không lệnh nào được chạy trong task này**. DB đích phải là DB ephemeral mới, không phải shared/production.

**Bước 0 — provision trước restore.** DBA/operator tạo các role (`campusops_migrator`, `campusops_app`, `campusops_importer`, optional `campusops_reader`). Với Trường hợp B (migration role không có quyền cài extension), DBA/operator phải pre-provision `vector` trước restore; với Trường hợp A, migration/restore role có thể tạo extension sau khi quyền đã được verify (§2.4). Password/DSN chỉ từ secret manager; không ghi vào script.

```bash
export RESTORE_ADMIN_DSN="..."          # admin của DB ephemeral, không print
export RESTORE_MIGRATION_DSN="..."      # campusops_migrator trên DB ephemeral
export RESTORE_APP_DSN="..."            # campusops_app trên cùng DB ephemeral

createdb --dbname="$RESTORE_ADMIN_DSN" agentic_rag_restore_test

# Extension đã được pre-provision bởi DBA/operator nếu cần (§2.4).
pg_restore --dbname="$RESTORE_MIGRATION_DSN" \
  --no-owner \
  --no-acl \
  --exit-on-error \
  --jobs=4 \
  "$BACKUP_FILE"

MIGRATION_DSN="$RESTORE_MIGRATION_DSN" alembic current
MIGRATION_DSN="$RESTORE_MIGRATION_DSN" python scripts/check_pg_schema.py

# Nếu manifest ghi revision NONE: preflight trả ADOPT_REQUIRED; operator stamp có audit
# theo §2.7 TRƯỚC lệnh dưới đây.
MIGRATION_DSN="$RESTORE_MIGRATION_DSN" alembic upgrade head   # expected no-op

# ACL không có trong dump: re-apply bằng script privilege đã review / 0002.
MIGRATION_DSN="$RESTORE_MIGRATION_DSN" scripts/reapply_privileges.sh

# Smoke bằng app role thật, không phải migrator.
APP_DATABASE_URL="$RESTORE_APP_DSN" python scripts/smoke_app_role.py
```

Không dùng `alembic -x env=restore current`: `env.py` thiết kế ở §2.3 chỉ đọc `MIGRATION_DSN`, chưa có plugin `-x`. Cơ chế truyền DSN rõ ràng là gán biến môi trường ngay trước lệnh (`MIGRATION_DSN="$RESTORE_MIGRATION_DSN" ...`, `APP_DATABASE_URL="$RESTORE_APP_DSN" ...`), không `set -x`, không echo DSN. Nếu sau này thêm `-x`, đó là implementation riêng phải test, không được giả định ở đây.

**Ownership sau restore.** Vì backup dùng `--no-owner --no-acl`, mọi object được tạo bởi role thực hiện `pg_restore`. Trong drill này role đó là `campusops_migrator`, nên:

- Schema `public`: owner phải khớp expected đã verify trong runbook; migrator có `CREATE`/`USAGE`. Không tự coi owner mặc định là đúng.
- `students`, `leave_history`, `chat_sessions`, `rag_meta`, `rag_parents`, `rag_chunks`, `alembic_version`: owner = `campusops_migrator`.
- Sequence `leave_history_id_seq`: owner = `campusops_migrator` (và vẫn `OWNED BY students.id` theo định nghĩa `bigserial`).
- Index baseline (kể cả `rag_chunks_hnsw`): owner theo table owner = `campusops_migrator`.
- Verify bằng `pg_class`/`pg_get_userbyid(relowner)` cho cả `relkind IN ('r','S','i')` trong `public`, rồi chạy `scripts/check_pg_schema.py`. Nếu restore chạy bằng role khác, preflight trả `OWNERSHIP_MISMATCH` → **FAIL**, làm lại trên DB ephemeral mới. Không tự `ALTER OWNER` trong drill; reconcile là bước operator/DBA riêng có backup và xác nhận.

**Re-apply privileges.** `--no-acl` loại bỏ GRANT khỏi dump; không được coi `pg_restore exit 0` là đủ. Chạy script privilege đã review (`db/roles.sql` / `0002_runtime_privileges` hoặc restore-specific privilege script) với `MIGRATION_DSN` trỏ DB restore để cấp lại đúng §3.2, §3.2.1, §3.2.2. Không dùng `GRANT ALL` mặc định cho bảng tương lai.

**Migrator continuity.** Sau restore, `campusops_migrator` phải là owner của `alembic_version` và các object, có `CREATE` trên schema cho revision sau, và chạy được `alembic current`/`alembic upgrade head` (no-op nếu revision khớp manifest). Nếu manifest `NONE`, làm theo §2.7: preflight phải trả `ADOPT_REQUIRED` (schema/ownership khớp nhưng thiếu `alembic_version`), operator audit rồi `stamp`, chạy lại preflight đến `EXACT`; không tự `upgrade từ base` trên schema đã tồn tại.

**App/import/reader smoke.** Dùng DSN của từng role để chứng minh quyền thực tế:

- `campusops_app`: `SELECT` student/RAG/session mẫu; `INSERT`/`UPDATE` session trong transaction rồi rollback; `CREATE TABLE` và `CREATE EXTENSION` phải bị từ chối.
- `campusops_importer`: `SELECT/INSERT/UPDATE students`, `SELECT/INSERT/DELETE leave_history`, sequence `USAGE/SELECT` OK; DDL bị từ chối.
- `campusops_reader` (nếu dùng): `SELECT` OK, `INSERT` bị từ chối.

**Điều kiện restore drill PASS** (phải thỏa tất cả, không chỉ dựa vào `pg_restore` exit code hay `alembic current`):

1. Checksum dump khớp manifest; manifest đủ các field theo §5.1.
2. `pg_restore --exit-on-error` thành công trên DB ephemeral mới; `pg_restore --list` không rỗng.
3. Extension `vector` tồn tại với version khớp manifest; dimension khớp `BASELINE_EMBEDDING_DIM` hoặc diff được giải thích bằng revision repair đã review.
4. Ownership của `public`, tables, sequence, indexes và `alembic_version` khớp expected; preflight không trả `OWNERSHIP_MISMATCH`.
5. GRANT đã re-apply; smoke xác nhận app/import/reader có đúng quyền và DDL/extension bị từ chối.
6. `alembic current` khớp revision trong manifest; với manifest `NONE` thì đã có operator audit, `stamp` từ trạng thái `ADOPT_REQUIRED` và `alembic current` khớp revision đã stamp; `alembic upgrade head` là no-op; migration role vẫn có thể chạy revision tiếp theo.
7. `scripts/check_pg_schema.py` trả `EXACT` (hoặc `EMPTY` trước upgrade nếu drill tạo DB rỗng), không `DRIFT`/`OWNERSHIP_MISMATCH`/`ADOPT_REQUIRED` chưa xử lý; gate đã chạy trước mọi `upgrade`/`stamp`.
8. Row counts/checksum mẫu của 6 bảng khớp source (hoặc diff có giải thích).
9. Smoke query RAG dense/sparse, student và session bằng role tương ứng thành công; không secret nào xuất hiện trong log.
10. Không dùng `--clean`, `DROP DATABASE` hay `TRUNCATE` trên DB thật; mọi thao tác dọn dẹp chỉ trên ephemeral.

### 5.3 pgvector handling trong restore

- `pg_dump` thường phát ra `CREATE EXTENSION vector` trong pre-data; `pg_restore` sẽ tạo extension nếu target có binary và role restore có quyền hợp lệ (Trường hợp A). Nếu restore role không có quyền (Trường hợp B), DBA/operator phải cài extension trước rồi restore; migration/restore path chỉ verify `pg_extension` và version (§2.4). Không cấp `SUPERUSER` cho app hay migration/restore role chỉ để dump tạo extension.
- Kiểm tra version pgvector giữa source/target; mismatch là fail, không tự upgrade extension trong restore drill.
- Index HNSW được khôi phục từ definition; thời gian rebuild có thể lớn. Với DB lớn, cân nhắc restore data trước rồi tạo HNSW trong bước post-data riêng; quyết định này cần benchmark, `UNKNOWN / NEEDS VERIFICATION`.
- Không coi `register_vector()` trong code là thay thế cho extension restore.

### 5.4 Retention và location

- Backup trước **mỗi** migration, cộng backup daily. Retention đề xuất: daily 30 ngày, weekly 12 tuần, monthly 12 tháng; tuỳ chính sách dữ liệu sinh viên.
- Lưu trên object storage加密/versioned/immutable, khác volume `pgdata`, tài khoản write-only cho job backup và read-only cho restore drill. Không lưu backup trong repo hay thư mục API mount.
- Mọi deletion theo retention phải có log; job cleanup không chạy trong migration path.
- Không commit credential storage vào source. Không đọc `.env` thật trong audit/design.

---

## 6. Docker Compose integration

### 6.1 Startup order design

```yaml
services:
  db:
    # pgvector/pgvector:pg16, volume pgdata, healthcheck pg_isready
    # Sau cutover: KHÔNG mount db/schema.sql vào /docker-entrypoint-initdb.d
  migrate:
    build: .
    command: ["sh", "-c", "python scripts/check_pg_schema.py && alembic upgrade head"]
    env_file: .env                    # hoặc secret mechanism; không inline DSN
    environment:
      - MIGRATION_DSN=${MIGRATION_DSN}
    depends_on:
      db:
        condition: service_healthy
    restart: "no"
  api:
    depends_on:
      db:
        condition: service_healthy
      migrate:
        condition: service_completed_successfully
```

`db` healthcheck hiện đã có ở `docker-compose.yml:15-19` và `deploy/docker-compose.prod.yml:16-20`. `api` hiện chỉ depends_on `db healthy` (`docker-compose.yml:44-46`, prod `:42-44`); M1 implementation sẽ thêm dependency vào `migrate`.

Migrate service luôn chạy preflight read-only trước `upgrade` và trước `stamp`. Preflight chỉ trả exit code `0` cho `EMPTY` hoặc `EXACT`. `ADOPT_REQUIRED` (schema/ownership khớp nhưng thiếu `alembic_version`) trả non-zero để service dừng; operator phải audit, `stamp`, rồi chạy lại preflight đến `EXACT` (§2.7). `DRIFT` và `OWNERSHIP_MISMATCH` cũng làm migrate exit không thành công; API không start. Không tự động `stamp`, không tự động `ALTER OWNER`.

### 6.2 Dev vs production

| Khía cạnh | Dev (`docker-compose.yml`) | Prod (`deploy/docker-compose.prod.yml`) |
|---|---|---|
| DB port | Expose `${DB_PORT:-5432}` | Không expose port |
| Init script | Legacy mount `db/schema.sql` (`docker-compose.yml:14`); gỡ trong M1.5 | Cùng mount (`deploy/...:15`); gỡ trong M1.5 cùng release với migrate dependency |
| Migration DSN | Có thể là local migrator user, vẫn từ env/secret, không hardcode | Bắt buộc `MIGRATION_DSN` tách khỏi app DSN |
| App DSN | `DATABASE_URL` compose hiện tại (`docker-compose.yml:31`) | `DATABASE_URL` prod (`:29`); nên tách sang `APP_DATABASE_URL` cho runtime role |
| Volume | `pgdata`, `./data:ro`, `./runs` | `pgdata`, `../data:ro`, `../runs`, Caddy volumes |
| Failure | Dừng stack, sửa migration, retry | Không start API/Caddy; giữ backup; operator quyết định, không tự downgrade |

**Nguồn schema duy nhất là Alembic.** `db/schema.sql` được giữ lại chỉ làm artifact legacy/tham khảo; nó **không** được mount vào `/docker-entrypoint-initdb.d` trong luồng migration mới. Thời điểm gỡ mount: trong **M1.5**, cùng change với việc thêm `migrate` dependency cho API, trước khi bất kỳ volume DB mới nào được tạo theo Compose mới — cả dev (`docker-compose.yml`) lẫn production (`deploy/docker-compose.prod.yml`). Sau đó fresh DB chỉ do Alembic tạo với `MIGRATION_DSN`, mọi object baseline thuộc `campusops_migrator`.

Không dùng phương án "giữ mount để backward compatibility" cho DB mới: bootstrap user (`POSTGRES_USER`) sẽ tạo bảng trước khi migrate chạy, làm migration role không sở hữu object → `OWNERSHIP_MISMATCH`. DB cũ đã tồn tại trước cutover chỉ được adopt nếu preflight trả `ADOPT_REQUIRED` (schema và ownership đã khớp, chưa có `alembic_version`) rồi mới `stamp` có audit; nếu trả `EXACT` thì đã có revision hợp lệ và không cần stamp; nếu trả trạng thái khác thì dừng và xử lý riêng. Không để hai cơ chế cùng tạo schema, vì `IF NOT EXISTS` che drift và che sai ownership.

### 6.3 Failure behavior

- `migrate` exit code != 0 → `api` không start do `service_completed_successfully`. Preflight trả `ADOPT_REQUIRED`, `DRIFT` hoặc `OWNERSHIP_MISMATCH` cũng là fail trước khi chạy `upgrade`; không tự `stamp` hay reconcile trong container.
- `migrate` `restart: "no"` để không loop; log error type, migration id, thông báo preflight; không log DSN/password.
- Transaction DDL PostgreSQL rollback revision lỗi; DB ở revision trước hoặc chưa stamp. Không tự `downgrade`, không tự restore production.
- CI nên chạy `docker compose config` và integration job trên Postgres ephemeral; `PG_TEST_DSN` chỉ trỏ DB vừa tạo trong job.
- Nếu migration chạy trước backup script và backup thiếu, thiết kế fail-fast: backup manifest là precondition của deploy.

---

## 7. Implementation plan M1.1 → M1.5

### M1.1 — Alembic skeleton + baseline revision

| Field | Design |
|---|---|
| Problem | Không có schema versioning; DDL rải rác và không có baseline deterministic. |
| Files tạo/change (tương lai) | `alembic.ini`, `db/migrations/env.py`, `db/migrations/script.py.mako`, `db/migrations/versions/0001_baseline_schema.py`, `pyproject.toml` (`migrate` extra: Alembic, SQLAlchemy, psycopg[pool], pgvector), `requirements.txt`, `docs/architecture/m1_database_runbook.md` (khởi tạo). |
| Input | DDL inventory §1; **embedding dimension đã verify** (hiện `UNKNOWN / NEEDS VERIFICATION`, chưa được phát hành) và sẽ là literal trong revision; `MIGRATION_DSN` từ secret/env; kết quả test extension §2.4 xác định Trường hợp A (migration được cài) hoặc Trường hợp B (DBA/operator cài trước, migration chỉ verify). |
| Output | Một Alembic head `0001_baseline_schema`; fresh DB do Alembic tạo có extension + 6 bảng + sequence + 3 index + `alembic_version`, mọi object baseline owned by `campusops_migrator`. |
| Rationale | Tách khung migration khỏi business schema; baseline hand-written để kiểm soát pgvector/generated column; không autogenerate. |
| Tests | Trên DB ephemeral: chạy 5 test extension §2.4 cho cả Trường hợp A/B; preflight `EMPTY` → `alembic upgrade head` → preflight `EXACT`; inspect `information_schema` với dimension literal; `alembic current`; DB có schema/ownership đúng nhưng không có version table → `ADOPT_REQUIRED`, sau operator audit/stamp → `EXACT`; đổi env `EMBEDDING_DIM` nhưng schema không đổi; `downgrade` phải raise lỗi và `alembic current` **không lùi**; log không chứa password. |
| Acceptance | `alembic heads` = 1; dimension baseline có evidence và hard-coded, không đọc env; preflight `EMPTY` trước upgrade và `EXACT` sau upgrade; `EXACT` chỉ khi có revision hợp lệ, còn schema đúng nhưng thiếu version table là `ADOPT_REQUIRED`; ownership baseline khớp migrator; baseline `downgrade` bị từ chối rõ ràng; A/B extension đã test trên target và không dùng `SUPERUSER`; không `CREATE/ALTER/DROP` trong runtime source bị thêm; full unit suite vẫn pass. |
| Rollback | Code: revert files trong review. DB ephemeral: drop test DB. Production: chưa apply; nếu đã apply, restore backup — không dùng destructive downgrade. |

### M1.2 — Adoption/drift verification + backup/restore runbook

| Field | Design |
|---|---|
| Problem | Existing DB có thể khác baseline; `IF NOT EXISTS` không phát hiện drift; chưa có backup workflow verified. |
| Files tạo/change (tương lai) | `db/migrations/schema_expectations.py`, `scripts/check_pg_schema.py`, `scripts/backup_pg.*`, `scripts/restore_pg.*`, `scripts/reapply_privileges.*`, `scripts/smoke_app_role.py`, runbook cập nhật, CI job ephemeral. |
| Input | Metadata read-only từ staging/ephemeral DB; backup manifest mẫu với đủ field §5.1 (PG version, pgvector version, dimension, revision, procedure version); role identifiers. |
| Output | Preflight report `EMPTY/EXACT/ADOPT_REQUIRED/DRIFT/OWNERSHIP_MISMATCH` kèm ownership/version diff; backup dump + manifest + sha256; restore drill report gồm ownership, re-applied grants, app/import/reader smoke và PASS checklist §5.2. |
| Rationale | Biến “never assume schema” thành gate cơ học trước `stamp`/`upgrade`; backup verified trước khi đụng schema. |
| Tests | Synthetic DBs: empty, exact baseline có revision, exact baseline không có `alembic_version`, drifted (sai type/thiếu index/sai dim), ownership mismatch (schema đúng nhưng owner sai ở bảng/sequence/index/`public`). Assert: empty→`EMPTY`, có revision→`EXACT`, không có version table→`ADOPT_REQUIRED` rồi stamp sau audit → `EXACT`, drifted→`DRIFT`, sai owner→`OWNERSHIP_MISMATCH`; preflight không tạo/sửa object; preflight là gate trước mọi upgrade/stamp. Restore dump sang ephemeral → chạy toàn bộ 10 PASS condition §5.2. |
| Acceptance | Không lệnh destructive chạy trên DB shared; `ADOPT_REQUIRED` không tự stamp, `DRIFT`/`OWNERSHIP_MISMATCH` không bao giờ được stamp/upgrade tự động và preflight không tự `ALTER OWNER`; checksum/manifest đủ field; restore drill chỉ PASS khi mọi condition §5.2 thỏa, không chỉ `pg_restore exit 0` hay `alembic current`. |
| Rollback | Không đổi schema; remove scripts/docs nếu hủy. Nếu đã stamp nhầm trên DB thật → restore backup đã verified. |

### M1.3 — Roles/privileges + `0002_runtime_privileges`

| Field | Design |
|---|---|
| Problem | Runtime role hiện không tách biệt; `db/readonly_role.sql` có placeholder credential; app role không được DDL/extension. |
| Files tạo/change (tương lai) | `db/roles.sql` (role names/grants template, **không password**), `db/migrations/versions/0002_runtime_privileges.py`, `.env.example` (tên env placeholders), runbook. |
| Input | Role/schema identifiers từ deployment env/secret manager, đã validate+quote theo §3.2.3; baseline tables từ M1.1. |
| Output | Migrator owns objects; app DML tối thiểu §3.2; importer có quyền bootstrap §3.2.1; reader SELECT-only; rule future privileges §3.2.2 được ghi vào runbook. |
| Rationale | Least privilege; tách DDL, runtime, import và read; tránh app/import role thành de-facto owner/superuser; extension chỉ theo Trường hợp A/B đã test §2.4. |
| Tests | Trên ephemeral: app role `CREATE TABLE`/`CREATE EXTENSION` → fail, SELECT/INSERT/UPDATE allowed; importer upsert student/leave_history allowed nhưng DDL fail; reader SELECT allowed, INSERT fail; GRANT re-apply sau restore `--no-acl` verified; identifier env chứa ký tự lạ bị reject, identifier hợp lệ được quote bằng `psycopg.sql.Identifier`/preparer (không string concat); value vẫn dùng bound parameter; future-table rule reviewed; no password in logs/source. |
| Acceptance | `campusops_app` và `campusops_importer` không superuser/DDL/extension; `campusops_migrator` cũng không `SUPERUSER` và chỉ cài extension ở Trường hợp A; grants đúng bảng; ownership restore đúng migrator; mọi identifier từ env được quote an toàn, không raw concat; `alembic current` = `0002_runtime_privileges`. |
| Rollback | Ephemeral: `REVOKE` theo script review. Production: revert code/config; nếu grant sai, operator revoke hoặc restore backup; không xoá role có data dependency. |

### M1.4 — Connection pool + remove runtime DDL

| Field | Design |
|---|---|
| Problem | Direct `psycopg.connect` rời rạc; `PgVectorStore` giữ một connection autocommit dùng chung; runtime tự DDL. |
| Files tạo/change (tương lai) | `src/agentic_rag/db.py` (mới), `config.py` (pool env), `factory.py`, `app.py` (lifespan), `cli.py`, `students.py`, `agent/memory.py`, `retrieval/pg_store.py`, tests. |
| Input | Pool configs; `APP_DATABASE_URL`, `IMPORT_DSN`, `STUDENTS_DATABASE_URL`; migration đã chạy xong (M1.1/M1.3); baseline dimension đã verify. |
| Output | Mọi PG runtime access qua pool; không còn `CREATE TABLE/EXTENSION/INDEX` trong runtime code path; `load_students_to_pg()` dùng import role và không đọc `db/schema.sql`; vector registration per connection. |
| Rationale | Tránh chia sẻ connection giữa thread; transaction rõ ràng; app role không cần DDL. |
| Tests | Unit suite full (`185 passed` baseline); PG ephemeral integration; concurrency 2 request cùng lấy 2 connection; vector query trên mọi connection; loader chạy bằng `IMPORT_DSN` OK và không thực thi `db/schema.sql`; grep không còn `psycopg.connect`/DDL trong runtime source. |
| Acceptance | `SESSION_STORE=postgres`, `STUDENT_SOURCE=postgres`, `VECTOR_STORE=pgvector` chạy được trên ephemeral đã migrate; memory/JSON fallback vẫn pass. |
| Rollback | Config-only về memory/JSON; revert code. DB đã migrate không cần hạ schema; runtime DDL không được khôi phục như cơ chế chính. |

### M1.5 — Compose/CI integration + cutover gate

| Field | Design |
|---|---|
| Problem | Migration chưa được đảm bảo chạy trước API; fresh DB vẫn phụ thuộc init script; CI chưa verify migration path. |
| Files tạo/change (tương lai) | `docker-compose.yml`, `deploy/docker-compose.prod.yml`, `Dockerfile` (deps), `.github/workflows/ci.yml`, `README.md`, runbook. |
| Input | Image chứa Alembic; DSNs from env/secret; backup gate. |
| Output | `db healthy → preflight → migrate success → api`; failure blocks startup; fresh DB từ Alembic duy nhất (không init mount) ở dev và prod; documented adopt/drift/ownership flow. |
| Rationale | Deployment atomic về mặt thứ tự; không bao giờ API chạy trên schema chưa migrate. |
| Tests | `docker compose config` dev/prod; assert không còn mount `db/schema.sql` vào initdb ở cả hai file; fresh volume up → preflight `EMPTY` → migrate → `alembic current` = head và owner migrator; simulate migrate fail/preflight fail → api không start; CI ephemeral PG integration; backup manifest + restore drill đạt 10 PASS condition §5.2 trước cutover; confirm no DB port in prod. |
| Acceptance | Không secret inline trong Compose; init script không còn được mount ở dev/prod và không phải runtime schema authority; fresh DB do Alembic tạo và ownership đúng migrator; API health có thể trả migration revision (không DSN). |
| Rollback | Revert Compose/CI/Dockerfile; DB migration giữ lại; fallback memory/JSON vẫn available bằng config. |

### M1 gates tóm tắt

| Gate | Điều kiện |
|---|---|
| G1.1 | Baseline schema khớp inventory trên ephemeral; một Alembic head; preflight `EMPTY`→upgrade, `ADOPT_REQUIRED`→operator audit/stamp→`EXACT`, `EXACT`→upgrade; ownership baseline khớp migrator; log không lộ DSN. |
| G1.2 | `ADOPT_REQUIRED` không tự stamp; `DRIFT` và `OWNERSHIP_MISMATCH` bị từ chối; preflight read-only không tự sửa; backup restore drill đạt 10 PASS condition. |
| G1.3 | App/import role không DDL/superuser; migration role không `SUPERUSER`, extension theo Trường hợp A/B đã verify; grant tối thiểu verified; identifier env được quote an toàn. |
| G1.4 | Không runtime DDL/direct connect rời rạc; all PG access qua pool. |
| G1.5 | Dev/prod compose đã gỡ init mount `db/schema.sql`; fresh DB do Alembic tạo; preflight là gate trước migrate; migration failure blocks API. |

---

## 8. Risks và unknowns

| Risk / unknown | Priority | Mitigation / verification |
|---|---|---|
| Existing production schema drift | P1 | Bắt buộc `check_pg_schema.py`; không stamp/upgrade khi drift; viết repair revision riêng. |
| Embedding dimension baseline chưa verify | P1 | `UNKNOWN / NEEDS VERIFICATION`; `768` chỉ là config default. M1.1 bị block tới khi có evidence; dimension khác baseline → drift/repair, không đổi env. |
| pgvector version/HNSW support chưa biết | P1 | `UNKNOWN / NEEDS VERIFICATION`; check `pg_available_extensions`, `extversion` trên ephemeral/staging. |
| Quyền `CREATE EXTENSION` của migrator trên managed PG | P1 | `UNKNOWN / NEEDS VERIFICATION`; 5 test §2.4 quyết định Trường hợp A (migration được cài) hoặc B (DBA/operator cài trước, migration chỉ verify). `GRANT CREATE` database/schema không đủ bằng chứng; không cấp `SUPERUSER` cho app hoặc migration role. |
| Ownership/GRANT sau restore `--no-owner --no-acl` | P1 | Restore bằng migrator; verify owner tables/sequence/index/`alembic_version`; re-apply GRANT; app role smoke; không PASS nếu chỉ `pg_restore exit 0`. |
| Production có dùng `load_students_to_pg()` hay không | P2 | `UNKNOWN / NEEDS VERIFICATION`; dù vậy vẫn tách `campusops_importer`, loader không DDL và không dùng migrator DSN. |
| Ownership existing DB bị giả đúng khi schema khớp | P1 | Preflight kiểm tra `public`/bảng/sequence/index/`alembic_version`; sai → `OWNERSHIP_MISMATCH`, dừng; reconcile bởi operator/DBA có backup + xác nhận. |
| `db/schema.sql` mount và migration cùng tạo bảng | P1 | Alembic là nguồn duy nhất; gỡ mount dev/prod trong M1.5 trước khi tạo volume mới; existing DB chỉ adopt qua preflight `ADOPT_REQUIRED` rồi stamp có audit, hoặc đã `EXACT` khi có revision hợp lệ. |
| Role/schema identifier từ env bị nối raw vào SQL | P2 | Validate whitelist + quote bằng `psycopg.sql.Identifier`/SQLAlchemy preparer; value dùng bound parameter; test reject ký tự lạ. |
| Pool sizing sai gappy connections | P2 | Công thức `max_size * workers + headroom < max_connections`; document trong config. |
| Backup chứa dữ liệu nhạy cảm sinh viên | P1 | Object storage encrypted/versioned, least privilege, retention, audit trail; không lưu local repo. |
| Flaky timing test M0 (`test_stream_timeout_after_provider_chunk_charges_partial_usage`) | P3 | Không sửa trong M1; theo dõi CI noise riêng. |
| `tools/traced.py` duplicate vẫn tồn tại | P3 | Không đụng; owner working tree quyết định ở M0 reconcile. |

---

## 9. Kết luận thiết kế

M1 không mở rộng mô hình dữ liệu nghiệp vụ; nó tạo **nền an toàn để mở rộng**: Alembic là nguồn schema duy nhất, baseline có version, role phân tách, pool có chủ sở hữu, backup restore được verify và startup order không cho API chạy trên schema chưa migrate. Điều kiện tiên quyết quan trọng nhất là **không tin rằng database hiện tại khớp baseline**, kể cả embedding dimension hay ownership: mọi DB phải qua preflight read-only. `EMPTY` được upgrade; `EXACT` (có revision hợp lệ) được upgrade; `ADOPT_REQUIRED` (schema/ownership khớp nhưng thiếu `alembic_version`) chỉ được stamp sau operator audit; `DRIFT` và `OWNERSHIP_MISMATCH` luôn dừng để operator/DBA xử lý có backup. Extension `vector` theo Trường hợp A do migration có quyền cài, hoặc Trường hợp B do DBA/operator cài trước và migration chỉ verify; không dùng `GRANT CREATE` làm bằng chứng quyền cài extension và không cấp `SUPERUSER` cho app hay migration role. `db/schema.sql` chỉ là artifact legacy, bị gỡ mount ở M1.5 cho cả dev và prod. `0001_baseline_schema` chưa phát hành vì dimension vẫn `UNKNOWN / NEEDS VERIFICATION`; restore drill chỉ PASS khi ownership, GRANT và smoke bằng app role đạt yêu cầu, không chỉ dựa vào exit code.

Tài liệu này là deliverable design duy nhất. Không có implementation, database, schema, Docker hay deployment configuration nào được thay đổi bởi task M1.0.
