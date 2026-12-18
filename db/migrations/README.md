# Alembic migrations — M1.1

Trạng thái hiện tại: **skeleton + baseline revision bị chặn có chủ đích**. Chưa được áp dụng lên database thật.

## Cấu trúc

- `alembic.ini`: chỉ khai báo `script_location`, không chứa DSN/password.
- `env.py`: resolve DSN, tạo engine Alembic riêng, không autogenerate, không log DSN.
- `migration_config.py`: pure function resolve/validate DSN; fallback dev cần flag rõ ràng.
- `versions/0001_baseline_schema.py`: baseline hand-written, deterministic, `downgrade()` luôn raise.
- `script.py.mako`: template có review checklist, không khuyến khích đọc env trong revision.

## Biến môi trường

| Biến | Bắt buộc | Ý nghĩa |
|---|---|---|
| `MIGRATION_DSN` | Có cho mọi chạy online/offline | DSN của `campusops_migrator`, inject từ secret manager. Không commit giá trị. |
| `ALLOW_DEV_DSN_FALLBACK=1` | Chỉ dev | Cho phép fallback sang `DATABASE_URL` khi chưa có `MIGRATION_DSN`. Bị từ chối nếu `APP_ENV=prod|production`. |
| `ALLOW_OFFLINE_MIGRATION_SQL=1` | Chỉ khi dùng `--sql` | Offline sinh SQL thuần; DSN phải không có password. Không phải chế độ production mặc định. |

Ví dụ (không echo DSN, không `set -x`):

```bash
MIGRATION_DSN="$MIGRATION_DSN" alembic heads
MIGRATION_DSN="$MIGRATION_DSN" alembic current
MIGRATION_DSN="$MIGRATION_DSN" alembic upgrade head
```

`alembic heads` không cần DB nhưng vẫn nên chạy với env nhất quán. `alembic upgrade stamp` chỉ được phép sau preflight M1.2.

## Trạng thái chặn của baseline

`0001_baseline_schema` chưa thể chạy vì:

1. `BASELINE_EMBEDDING_DIM = None` — chưa có evidence từ `pg_attribute.atttypmod`. `EMBEDDING_DIM=768` trong config là default runtime, không phải bằng chứng schema.
2. `EXTENSION_PROVISIONING_MODE = "B"` — mặc định an toàn; chưa có 5 test trên target để chọn Trường hợp A.
3. `EXPECTED_PGVECTOR_VERSION = None` — chưa có version đã verify để khóa expectation.

Trước khi phát hành, DBA/operator phải ghi runbook riêng (ngoài repo secrets): ngày, host/db đã che, lệnh verify, giá trị dimension, pgvector version và kết quả test quyền `CREATE EXTENSION`. Sau đó sửa các literal trên trong một reviewed change; revision đã chạy ở production không được sửa âm thầm.

## Luồng fresh / adopt / drift (theo thiết kế M1.0)

- Fresh DB: preflight `EMPTY` → `alembic upgrade head` → preflight lại `EXACT`.
- Existing DB đã có revision đúng: preflight `EXACT` → `upgrade head` (không `stamp`).
- Existing DB khớp schema/ownership nhưng thiếu `alembic_version`: preflight `ADOPT_REQUIRED` → operator audit → `alembic stamp 0001_baseline_schema` → preflight `EXACT` → `upgrade head`.
- `DRIFT` hoặc `OWNERSHIP_MISMATCH`: dừng, backup, repair/reconcile riêng. `IF NOT EXISTS` không sửa drift.

`scripts/check_pg_schema.py` thuộc M1.2; M1.1 chưa tạo script này và không tự `stamp`/`ALTER OWNER`.

## Rollback

Không dùng `alembic downgrade` cho baseline. `downgrade()` raise có chủ đích để transaction rollback mà không lùi version metadata. Production rollback là restore backup đã verify theo §5 của design.
