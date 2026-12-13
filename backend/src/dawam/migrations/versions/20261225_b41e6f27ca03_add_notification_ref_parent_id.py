"""Add the optional parent id of a notification's referenced object.

Revision ID: b41e6f27ca03
Revises: f2c8d4a6b913
Create Date: 2026-12-25 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b41e6f27ca03"
down_revision: str | Sequence[str] | None = "f2c8d4a6b913"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("notifications", sa.Column("ref_parent_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("notifications", "ref_parent_id")
