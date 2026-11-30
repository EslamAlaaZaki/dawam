"""Remember when the latest scoring run of a Data Warehouse failed, and why.

Revision ID: c5a9d3e7b184
Revises: b7d2f4a9c613
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5a9d3e7b184"
down_revision: str | Sequence[str] | None = "b7d2f4a9c613"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "data_warehouses", sa.Column("score_failed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "data_warehouses", sa.Column("score_failure_reason", sa.String(length=300), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("data_warehouses", "score_failure_reason")
    op.drop_column("data_warehouses", "score_failed_at")
