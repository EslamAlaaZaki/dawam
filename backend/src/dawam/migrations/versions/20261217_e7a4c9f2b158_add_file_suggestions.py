"""Suggested files: the file_suggestions table, and the ``ai_generated`` file kind (#721).

Every file the Assistant writes waits in a file area's Suggested tab until a member accepts
it, so the file Change Sets go: pending ones could no longer be accepted.

Revision ID: e7a4c9f2b158
Revises: d6f3b8e1a247
Create Date: 2026-12-17 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7a4c9f2b158"
down_revision: str | Sequence[str] | None = "d6f3b8e1a247"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The items go with them (``change_set_items.change_set_id`` cascades).
DELETE_FILE_CHANGE_SETS = """
DELETE FROM change_sets
WHERE status = 'pending'
AND scope ->> 'kind' = 'file'
"""


def upgrade() -> None:
    op.execute(DELETE_FILE_CHANGE_SETS)
    op.drop_constraint(op.f("ck_workspace_files_kind"), "workspace_files", type_="check")
    op.create_check_constraint(
        op.f("ck_workspace_files_kind"),
        "workspace_files",
        "kind IN ('generated', 'uploaded', 'ai_generated')",
    )
    op.create_table(
        "file_suggestions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("owner_kind", sa.String(length=16), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("mime", sa.String(length=100), nullable=False),
        sa.Column("storage_key", sa.String(length=64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("base_file_id", sa.Uuid(), nullable=True),
        sa.Column("base_storage_key", sa.String(length=64), nullable=True),
        sa.Column("origin", sa.String(length=8), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("suggested_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "owner_kind IN ('source_system', 'data_warehouse')",
            name=op.f("ck_file_suggestions_owner_kind"),
        ),
        sa.CheckConstraint("origin IN ('chat', 'job')", name=op.f("ck_file_suggestions_origin")),
        sa.ForeignKeyConstraint(
            ["suggested_by"],
            ["users.id"],
            name=op.f("fk_file_suggestions_suggested_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_file_suggestions_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_file_suggestions")),
        sa.UniqueConstraint(
            "workspace_id",
            "owner_kind",
            "owner_id",
            "name",
            name=op.f("uq_file_suggestions_workspace_id"),
        ),
    )


def downgrade() -> None:
    # Suggestion blobs in storage are left orphaned; acceptable for a downgrade.
    op.drop_table("file_suggestions")
    op.execute("UPDATE workspace_files SET kind = 'generated' WHERE kind = 'ai_generated'")
    op.drop_constraint(op.f("ck_workspace_files_kind"), "workspace_files", type_="check")
    op.create_check_constraint(
        op.f("ck_workspace_files_kind"),
        "workspace_files",
        "kind IN ('generated', 'uploaded')",
    )
