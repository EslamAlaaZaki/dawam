"""ai review scoring version: which rule scored a review (null: the AI chose the scores).

Revision ID: e7b2c4d8f915
Revises: d5a9c3e7f182
Create Date: 2026-12-23 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7b2c4d8f915"
down_revision: str | Sequence[str] | None = "d5a9c3e7f182"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ai_evaluations", sa.Column("scoring_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("ai_evaluations", "scoring_version")
