"""A skipped action keeps the id of the object it is about (Auto-link: the KPI) (#702).

Revision ID: f2b6d8a4c917
Revises: e7a3c9d1b524
Create Date: 2026-12-12 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2b6d8a4c917"
down_revision: str | Sequence[str] | None = "e7a3c9d1b524"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("skipped_actions", sa.Column("object_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("skipped_actions", "object_id")
