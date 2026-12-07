"""Workspace memory goes (#723, ADR 0012).

Pending ``memory_item`` Change Set items are deleted (a Change Set left empty goes too), then the
``memory_items`` table is dropped. The ``memory_item`` enum value stays for history.

Revision ID: c5e9a2d7b413
Revises: b4d8f1a6c239
Create Date: 2026-12-15 09:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5e9a2d7b413"
down_revision: str | Sequence[str] | None = "b4d8f1a6c239"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM change_set_items WHERE object_type = 'memory_item' "
        "AND change_set_id IN (SELECT id FROM change_sets WHERE status = 'pending')"
    )
    op.execute(
        "DELETE FROM change_sets WHERE status = 'pending' "
        "AND id NOT IN (SELECT change_set_id FROM change_set_items)"
    )
    op.drop_index("ix_memory_items_workspace", table_name="memory_items")
    op.drop_table("memory_items")


def downgrade() -> None:
    # The table comes back empty; deleted Change Sets and items are not restored.
    op.create_table(
        "memory_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("text", sa.String(length=500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_memory_items_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_items")),
    )
    op.create_index(
        "ix_memory_items_workspace", "memory_items", ["workspace_id", "created_at"], unique=False
    )
