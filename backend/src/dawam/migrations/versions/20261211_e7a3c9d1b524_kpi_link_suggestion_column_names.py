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


def downgrade() -> None:
    op.drop_column("kpi_link_suggestions", "column_names")
