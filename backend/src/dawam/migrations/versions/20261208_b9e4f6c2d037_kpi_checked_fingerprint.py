"""one checked fingerprint on a KPI, for its links and its mark.

Revision ID: b9e4f6c2d037
Revises: a8d3e5b1c926
Create Date: 2026-12-08 09:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b9e4f6c2d037"
down_revision: str | Sequence[str] | None = "a8d3e5b1c926"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("kpis", "not_computable_fingerprint", new_column_name="checked_fingerprint")


def downgrade() -> None:
    op.alter_column("kpis", "checked_fingerprint", new_column_name="not_computable_fingerprint")
