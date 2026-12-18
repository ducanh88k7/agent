"""baseline schema

Revision ID: 0001_baseline_schema
Revises: None
Create Date: 2026-12-17

Revision này CHƯA được phép phát hành: BASELINE_EMBEDDING_DIM chưa có evidence từ
pg_attribute.atttypmod. Khi đã verify, thay literal bằng số đó trong một reviewed change,
không đọc EMBEDDING_DIM/os.getenv/config lúc chạy.

Extension mặc định theo Trường hợp B an toàn: DBA/operator pre-provision `vector`;
migration chỉ verify. Trường hợp A chỉ được bật sau khi đã test quyền trên target.
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0001_baseline_schema"
down_revision = None
branch_labels = None
depends_on = None

# UNKNOWN / NEEDS VERIFICATION. Chỉ thay bằng literal đã verify có evidence trong runbook.
BASELINE_EMBEDDING_DIM: int | None = None

# A = migration role đã verify có quyền CREATE EXTENSION; B = pre-provision, migration chỉ verify.
# Đây là hằng số được review, KHÔNG phải env var và không tự đoán quyền lúc chạy.
EXTENSION_PROVISIONING_MODE = "B"

# None = extension đã tồn tại là đủ cho skeleton; khi có evidence version, cố định ở đây.
EXPECTED_PGVECTOR_VERSION: str | None = None


def _require_verified_dimension() -> int:
    if not isinstance(BASELINE_EMBEDDING_DIM, int) or BASELINE_EMBEDDING_DIM <= 0:
        raise RuntimeError(
            "baseline embedding dimension is UNKNOWN / NEEDS VERIFICATION; "
            "verify rag_chunks.embedding via pg_attribute.atttypmod and set "
            "BASELINE_EMBEDDING_DIM to a reviewed literal before running 0001"
        )
    return BASELINE_EMBEDDING_DIM


def _verify_extension() -> None:
    """Trường hợp A có thể tạo extension; Trường hợp B chỉ đọc và fail rõ ràng."""
    bind = op.get_bind()
    row = bind.execute(
        text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
    ).first()

    if EXTENSION_PROVISIONING_MODE == "A":
        if row is None:
            op.execute("CREATE EXTENSION IF NOT EXISTS vector")
            row = bind.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            ).first()
    elif EXTENSION_PROVISIONING_MODE != "B":
        raise RuntimeError(
            f"unsupported EXTENSION_PROVISIONING_MODE={EXTENSION_PROVISIONING_MODE!r}; "
            "expected 'A' or 'B'"
        )

    if row is None:
        raise RuntimeError(
            "pgvector extension 'vector' is missing; provision it out-of-band "
            "before migration (case B) or verify case A in the runbook"
        )
    if EXPECTED_PGVECTOR_VERSION is not None and row[0] != EXPECTED_PGVECTOR_VERSION:
        raise RuntimeError("installed pgvector version does not match reviewed expectation")


def upgrade() -> None:
    # Guard chạy trước mọi DDL: dimension chưa verify thì không tạo schema sai.
    dim = _require_verified_dimension()
    if dim > 2000:
        raise RuntimeError(
            "verified embedding dimension exceeds pgvector HNSW limit (2000); "
            "design a separate index revision before running baseline"
        )
    _verify_extension()

    # Identifier ở đây là literal cố định trong revision; không nối giá trị từ env.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS students (
            student_id          text PRIMARY KEY,
            name                text NOT NULL,
            major               text NOT NULL,
            gpa_semester        numeric(3,2) CHECK (gpa_semester BETWEEN 0 AND 4),
            conduct_score       integer CHECK (conduct_score BETWEEN 0 AND 100),
            discipline          text NOT NULL DEFAULT 'không',
            failed_courses      integer NOT NULL DEFAULT 0 CHECK (failed_courses >= 0),
            credits_registered  integer NOT NULL DEFAULT 0 CHECK (credits_registered >= 0),
            current_semester    text NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS leave_history (
            id          bigserial PRIMARY KEY,
            student_id  text NOT NULL REFERENCES students(student_id) ON DELETE CASCADE,
            semester    text NOT NULL,
            reason      text,
            UNIQUE (student_id, semester)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_sessions (
            session_id  text PRIMARY KEY,
            user_id     text,
            turns       jsonb NOT NULL DEFAULT '[]'::jsonb,
            created_at  timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at  timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_meta (
            key   text PRIMARY KEY,
            value jsonb
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_parents (
            id       text PRIMARY KEY,
            doc_id   text,
            title    text,
            text     text,
            metadata jsonb
        )
        """
    )
    # dim là int đã verify, nên interpolation ở đây không phải SQL injection từ env.
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS rag_chunks (
            id text PRIMARY KEY,
            doc_id text,
            parent_id text REFERENCES rag_parents(id) ON DELETE CASCADE,
            body text,
            text text,
            metadata jsonb,
            embedding vector({dim}),
            tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', fts_text)) STORED,
            fts_text text
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS rag_chunks_tsv ON rag_chunks USING gin (tsv)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS rag_chunks_meta ON rag_chunks USING gin (metadata)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS rag_chunks_hnsw "
        "ON rag_chunks USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    # Không no-op: no-op sẽ lùi alembic_version trong khi schema vẫn giữ nguyên.
    raise RuntimeError("baseline downgrade is prohibited; use verified backup/restore")
