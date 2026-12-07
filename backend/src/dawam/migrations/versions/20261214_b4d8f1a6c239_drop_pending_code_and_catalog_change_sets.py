"""Pending System Code and catalog Change Sets go (#728).

A System Code is locked once Staging exists, so no ``system_code_change`` Change Set is proposed
any more; catalog changes come from the Suggest data catalog job, so no Change Set carries
``source_table`` or ``source_column`` items. Pending ones could no longer be accepted.

Revision ID: b4d8f1a6c239
Revises: a3c7e9b2d518
Create Date: 2026-12-14 09:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b4d8f1a6c239"
down_revision: str | Sequence[str] | None = "a3c7e9b2d518"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# The items go with them (``change_set_items.change_set_id`` cascades).
DELETE = """
DELETE FROM change_sets
WHERE status = 'pending'
AND (
    origin = 'system_code_change'
    OR id IN (
        SELECT change_set_id FROM change_set_items
        WHERE object_type IN ('source_table', 'source_column')
    )
)
"""


def upgrade() -> None:
    op.execute(DELETE)


def downgrade() -> None:
    # Deleted Change Sets are not restored.
    pass
