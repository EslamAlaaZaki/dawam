"""mark a KPI as one the model can't compute yet.

Revision ID: e6b1d4f8a203
Revises: d5a9c3e7b182
Create Date: 2026-12-05 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e6b1d4f8a203"
down_revision: str | Sequence[str] | None = "d5a9c3e7b182"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("kpis", sa.Column("not_computable_note", sa.String(length=1000), nullable=True))
    op.add_column("kpis", sa.Column("not_computable_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("kpis", "not_computable_at")
    op.drop_column("kpis", "not_computable_note")
