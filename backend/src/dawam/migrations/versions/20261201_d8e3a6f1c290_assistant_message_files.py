"""Remember the Workspace files a member @mentioned in an assistant message.

Revision ID: d8e3a6f1c290
Revises: c5a9d3e7b184
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8e3a6f1c290"
down_revision: str | Sequence[str] | None = "c5a9d3e7b184"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "assistant_message_files",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("source_kind", sa.String(length=16), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("source_name", sa.String(length=200), nullable=False),
        sa.CheckConstraint(
            "source_kind IN ('source_system', 'data_warehouse')",
            name=op.f("ck_assistant_message_files_source_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["assistant_messages.id"],
            name=op.f("fk_assistant_message_files_message_id_assistant_messages"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", "file_id", name=op.f("pk_assistant_message_files")),
    )


def downgrade() -> None:
    op.drop_table("assistant_message_files")
