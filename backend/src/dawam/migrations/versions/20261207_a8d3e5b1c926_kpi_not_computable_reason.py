"""split can't be computed: a reason and Staging tables on the mark and the suggestion.

Revision ID: a8d3e5b1c926
Revises: f7c2a9d4e815
Create Date: 2026-12-07 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a8d3e5b1c926"
down_revision: str | Sequence[str] | None = "f7c2a9d4e815"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("kpis", sa.Column("not_computable_reason", sa.String(length=16), nullable=True))
    op.add_column(
        "kpis",
        sa.Column(
            "not_computable_tables",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
    )
    op.add_column(
        "kpis", sa.Column("not_computable_fingerprint", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "kpi_link_suggestions",
        sa.Column("cannot_compute_reason", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "kpi_link_suggestions",
        sa.Column(
            "staging_tables",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("kpi_link_suggestions", "staging_tables")
    op.drop_column("kpi_link_suggestions", "cannot_compute_reason")
    op.drop_column("kpis", "not_computable_fingerprint")
    op.drop_column("kpis", "not_computable_tables")
    op.drop_column("kpis", "not_computable_reason")
