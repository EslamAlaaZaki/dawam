"""Close the Change Sets that still wait on relationship decisions (#676).

Relationships are no longer decided through a Change Set: the assistant starts the Find
relationships job and the member accepts or rejects each suggestion in the Relationships tab.
Every open ``source_relationship`` item is rejected, and a pending Change Set left with no
open item takes the status its items imply, so nothing waits on the removed handler.

Revision ID: e4b7c2d9a615
Revises: d8e3a6f1c290
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4b7c2d9a615"
down_revision: str | Sequence[str] | None = "d8e3a6f1c290"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REASON = (
    "Relationships are no longer decided in a Change Set: accept or reject them in "
    "Source schema > Relationships."
)


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE change_set_items SET status = 'rejected', status_reason = :reason "
            "WHERE object_type = 'source_relationship' "
            "AND status IN ('pending', 'needs_owner')"
        ).bindparams(reason=REASON)
    )
    # The same rule as the engine's ``_close_state``: no accepted item is rejected, all
    # accepted is applied, some is partially applied.
    op.execute(
        """
        UPDATE change_sets cs SET status = CASE
            WHEN NOT EXISTS (
                SELECT 1 FROM change_set_items i
                WHERE i.change_set_id = cs.id AND i.status = 'accepted'
            ) THEN 'rejected'
            WHEN NOT EXISTS (
                SELECT 1 FROM change_set_items i
                WHERE i.change_set_id = cs.id AND i.status <> 'accepted'
            ) THEN 'applied'
            ELSE 'partially_applied'
        END,
        applied_at = now()
        WHERE cs.status = 'pending'
        AND EXISTS (
            SELECT 1 FROM change_set_items i
            WHERE i.change_set_id = cs.id AND i.object_type = 'source_relationship'
        )
        AND NOT EXISTS (
            SELECT 1 FROM change_set_items i
            WHERE i.change_set_id = cs.id AND i.status IN ('pending', 'needs_owner')
        )
        """
    )


def downgrade() -> None:
    """The decisions are not reopened: the handler that applied them is gone."""
