"""Pending propagation Change Sets and impact alerts go (#727).

An edit in the UI now applies what it reaches downstream at once, so no ``propagation``
Change Set is proposed any more and "Fix impacts" is gone. Pending ones could no longer be
accepted, and the ``impact_alert`` notifications that linked to them go too.

Revision ID: f8b5d1e3a269
Revises: e7a4c9f2b158
Create Date: 2026-12-18 09:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f8b5d1e3a269"
down_revision: str | Sequence[str] | None = "e7a4c9f2b158"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The items go with them (``change_set_items.change_set_id`` cascades).
DELETE = """
DELETE FROM change_sets
WHERE status = 'pending'
AND origin = 'propagation'
"""


def upgrade() -> None:
    op.execute(DELETE)
    op.execute("DELETE FROM notifications WHERE kind = 'impact_alert'")


def downgrade() -> None:
    # Deleted Change Sets are not restored.
    pass
