"""Change Sets are removed: their tables and the audit trail's link to them go (#699).

Every source of Change Sets has been replaced by a direct apply or by a tab of suggestions
reviewed row by row. Whatever a Change Set applied was also written to the audit log and
Activity, and those stay; the pending ones can no longer be reviewed, so they go with the
notifications that linked to them, then ``change_sets`` and ``change_set_items``, and the
``audit_entries.change_set_id`` column that pointed at them.

Revision ID: b1d7e3f5a482
Revises: a9c6e2f4b370
Create Date: 2026-12-20 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b1d7e3f5a482"
down_revision: str | Sequence[str] | None = "a9c6e2f4b370"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM notifications WHERE ref_type = 'change_set'")
    op.drop_column("audit_entries", "change_set_id")
    op.drop_table("change_set_items")
    op.drop_table("change_sets")


def downgrade() -> None:
    # Dropped Change Sets are not restored.
    op.add_column("audit_entries", sa.Column("change_set_id", sa.Uuid(), nullable=True))
