"""Auto-link suggestions keep the names of the columns they link, to tell a rename (#702).

Revision ID: e7a3c9d1b524
Revises: d4e8b2f6a173
Create Date: 2026-12-11 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e7a3c9d1b524"
down_revision: str | Sequence[str] | None = "d4e8b2f6a173"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


BACKFILL = """
UPDATE kpi_link_suggestions AS s SET column_names = n.names
FROM (
    SELECT s2.kpi_id, jsonb_object_agg(c.id::text, t.name || '.' || c.name) AS names
    FROM kpi_link_suggestions AS s2
    CROSS JOIN LATERAL jsonb_array_elements_text(s2.columns) AS e(id)
    JOIN dw_columns AS c ON c.id::text = e.id
    JOIN dw_tables AS t ON t.id = c.table_id
    GROUP BY s2.kpi_id
) AS n
WHERE s.kpi_id = n.kpi_id
"""


def upgrade() -> None:
    op.add_column(
        "kpi_link_suggestions",
        sa.Column(
            "column_names",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    # Waiting suggestions take today's names of their columns that still exist, so a later
    # rename makes them out of date too.
    op.execute(BACKFILL)


def downgrade() -> None:
    op.drop_column("kpi_link_suggestions", "column_names")
