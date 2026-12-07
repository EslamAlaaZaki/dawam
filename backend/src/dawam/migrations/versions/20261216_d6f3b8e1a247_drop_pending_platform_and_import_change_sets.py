"""Pending platform change and mapping import Change Sets go (#725).

The target platform is locked once the Data Warehouse has tables or KPI formulas, so no
``platform_change`` Change Set is proposed any more, and the mapping sheet is export only, so no
``import`` Change Set is either. Pending ones could no longer be accepted.

Revision ID: d6f3b8e1a247
Revises: c5e9a2d7b413
Create Date: 2026-12-16 09:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d6f3b8e1a247"
down_revision: str | Sequence[str] | None = "c5e9a2d7b413"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The items go with them (``change_set_items.change_set_id`` cascades).
DELETE = """
DELETE FROM change_sets
WHERE status = 'pending'
AND origin IN ('platform_change', 'import')
"""


def upgrade() -> None:
    op.execute(DELETE)


def downgrade() -> None:
    # Deleted Change Sets are not restored.
    pass
