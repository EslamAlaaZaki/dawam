"""Auto-link suggestions carry Formula SQL; ``kpis.checked_fingerprint`` goes (#706).

Revision ID: a3c7e9b2d518
Revises: f2b6d8a4c917
Create Date: 2026-12-13 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3c7e9b2d518"
down_revision: str | Sequence[str] | None = "f2b6d8a4c917"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


BACKFILL = """
UPDATE kpi_link_suggestions AS s SET kpi_formula_sql = k.formula_sql
FROM kpis AS k
WHERE k.id = s.kpi_id
"""


def upgrade() -> None:
    op.add_column("kpi_link_suggestions", sa.Column("formula_sql", sa.Text(), nullable=True))
    op.add_column("kpi_link_suggestions", sa.Column("kpi_formula_sql", sa.Text(), nullable=True))
    # Waiting suggestions take the KPI's SQL now, so only a later change makes them out of date.
    op.execute(BACKFILL)
    # Nothing is remembered: a rejected suggestion may come back on the next run.
    op.drop_column("kpis", "checked_fingerprint")


def downgrade() -> None:
    op.add_column("kpis", sa.Column("checked_fingerprint", sa.String(length=64), nullable=True))
    op.drop_column("kpi_link_suggestions", "kpi_formula_sql")
    op.drop_column("kpi_link_suggestions", "formula_sql")
