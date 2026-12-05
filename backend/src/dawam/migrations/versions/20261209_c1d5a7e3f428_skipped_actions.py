"""skipped actions of the latest DW generation, mapping and Auto-link runs (#702).

Revision ID: c1d5a7e3f428
Revises: b9e4f6c2d037
Create Date: 2026-12-09 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1d5a7e3f428"
down_revision: str | Sequence[str] | None = "b9e4f6c2d037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "skipped_actions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("layer", sa.String(length=8), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "source IN ('dw_generation', 'mapping', 'auto_link')",
            name=op.f("ck_skipped_actions_source"),
        ),
        sa.CheckConstraint(
            "layer IN ('core', 'mart', 'kpi')", name=op.f("ck_skipped_actions_layer")
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name=op.f("fk_skipped_actions_workspace_id_workspaces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_skipped_actions")),
    )
    op.create_index(
        "ix_skipped_actions_scope",
        "skipped_actions",
        ["workspace_id", "source", "layer"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_skipped_actions_scope", table_name="skipped_actions")
    op.drop_table("skipped_actions")
