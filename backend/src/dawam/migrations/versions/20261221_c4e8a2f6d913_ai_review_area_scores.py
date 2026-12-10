"""ai review area scores: one AI review of the whole Data Warehouse, with a score per area.

The per-Layer evaluations are deleted: they have no scores and no area.

Revision ID: c4e8a2f6d913
Revises: b1d7e3f5a482
Create Date: 2026-12-21 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a2f6d913"
down_revision: str | Sequence[str] | None = "b1d7e3f5a482"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM ai_evaluations")
    op.drop_index("ix_ai_evaluations_dw_layer_created_at", table_name="ai_evaluations")
    op.drop_column("ai_evaluations", "layer")
    op.add_column("ai_evaluations", sa.Column("area_scores", sa.JSON(), nullable=False))
    op.add_column("ai_evaluations", sa.Column("tables_read", sa.Integer(), nullable=False))
    op.add_column("ai_evaluations", sa.Column("kpis_read", sa.Integer(), nullable=False))
    op.add_column("ai_evaluations", sa.Column("truncated", sa.Boolean(), nullable=False))
    op.add_column("ai_evaluations", sa.Column("job_id", sa.Uuid(), nullable=True))
    op.create_index(
        "ix_ai_evaluations_dw_created_at", "ai_evaluations", ["data_warehouse_id", "created_at"]
    )


def downgrade() -> None:
    op.execute("DELETE FROM ai_evaluations")
    op.drop_index("ix_ai_evaluations_dw_created_at", table_name="ai_evaluations")
    for column in ("job_id", "truncated", "kpis_read", "tables_read", "area_scores"):
        op.drop_column("ai_evaluations", column)
    op.add_column("ai_evaluations", sa.Column("layer", sa.String(length=16), nullable=False))
    op.create_index(
        "ix_ai_evaluations_dw_layer_created_at",
        "ai_evaluations",
        ["data_warehouse_id", "layer", "created_at"],
    )
