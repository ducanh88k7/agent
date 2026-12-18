"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}

Review checklist:
- DDL được viết tay, không autogenerate.
- Không đọc env/config/os.getenv trong revision đã phát hành.
- Mọi literal (đặc biệt embedding dimension) đã được verify và cố định.
- downgrade() phải rõ ràng; rollback production dùng backup/restore.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
