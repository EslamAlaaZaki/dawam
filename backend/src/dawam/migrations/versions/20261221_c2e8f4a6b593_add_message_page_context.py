"""A member's message keeps the page it was sent from, so Retry asks again from there (#739).

Revision ID: c2e8f4a6b593
Revises: c4e8a2f6d913
Create Date: 2026-12-21 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c2e8f4a6b593"
down_revision: str | Sequence[str] | None = "c4e8a2f6d913"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "assistant_messages",
        sa.Column("page_context", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("assistant_messages", "page_context")
