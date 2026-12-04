"""add kpi link suggestions: what the Auto-link job suggests, waiting for a decision.

Revision ID: f7c2a9d4e815
Revises: e6b1d4f8a203
Create Date: 2026-12-06 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f7c2a9d4e815"
down_revision: str | Sequence[str] | None = "e6b1d4f8a203"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "kpi_link_suggestions",
        sa.Column("kpi_id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column(
            "columns",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("cannot_compute_note", sa.String(length=1000), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["kpi_id"], ["kpis.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("kpi_id"),
    )
    op.create_index(
        op.f("ix_kpi_link_suggestions_workspace_id"),
        "kpi_link_suggestions",
        ["workspace_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_kpi_link_suggestions_workspace_id"), table_name="kpi_link_suggestions")
    op.drop_table("kpi_link_suggestions")
