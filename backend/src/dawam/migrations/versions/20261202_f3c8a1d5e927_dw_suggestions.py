"""DW generation suggestions, and close the pending generation Change Sets (#678).

The AI generator no longer ends in a Change Set: a Core or Mart run writes one
``dw_suggestions`` row per change, which an owner or editor accepts or rejects in Model >
Suggested. Every open item of a pending generation Change Set (scope kind ``dw_generation``)
is rejected, and the Change Set takes the status its items imply, so nothing waits on the
removed path.

Revision ID: f3c8a1d5e927
Revises: e4b7c2d9a615
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3c8a1d5e927"
down_revision: str | Sequence[str] | None = "e4b7c2d9a615"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REASON = (
    "DW generation no longer ends in a Change Set: press Generate Core layer or Generate "
    "Mart layer and accept or reject each suggestion in Model > Suggested."
)


def upgrade() -> None:
    op.create_table(
        "dw_suggestions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("data_warehouse_id", sa.Uuid(), nullable=False),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("table_id", sa.Uuid(), nullable=False),
        sa.Column("table_name", sa.String(length=128), nullable=False),
        sa.Column("column_name", sa.String(length=128), nullable=True),
        sa.Column("object_type", sa.String(length=16), nullable=False),
        sa.Column("operation", sa.String(length=8), nullable=False),
        sa.Column("object_id", sa.Uuid(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("base_values", sa.JSON(), nullable=True),
        sa.Column("depends_on", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("layer IN ('core', 'mart')", name=op.f("ck_dw_suggestions_layer")),
        sa.CheckConstraint(
            "kind IN ('table', 'date', 'column', 'change', 'conflict')",
            name=op.f("ck_dw_suggestions_kind"),
        ),
        sa.CheckConstraint(
            "operation IN ('create', 'update')", name=op.f("ck_dw_suggestions_operation")
        ),
        sa.ForeignKeyConstraint(
            ["data_warehouse_id"],
            ["data_warehouses.id"],
            name=op.f("fk_dw_suggestions_data_warehouse_id_data_warehouses"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dw_suggestions")),
    )
    op.create_index(
        "ix_dw_suggestions_layer", "dw_suggestions", ["data_warehouse_id", "layer"], unique=False
    )
    op.create_index(
        op.f("ix_dw_suggestions_table_id"), "dw_suggestions", ["table_id"], unique=False
    )

    op.execute(
        sa.text(
            "UPDATE change_set_items SET status = 'rejected', status_reason = :reason "
            "WHERE status IN ('pending', 'needs_owner') AND change_set_id IN ("
            "SELECT id FROM change_sets WHERE scope->>'kind' = 'dw_generation')"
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
        WHERE cs.status = 'pending' AND cs.scope->>'kind' = 'dw_generation'
        """
    )


def downgrade() -> None:
    """The closed Change Sets are not reopened: the path that applied them is gone."""
    op.drop_index(op.f("ix_dw_suggestions_table_id"), table_name="dw_suggestions")
    op.drop_index("ix_dw_suggestions_layer", table_name="dw_suggestions")
    op.drop_table("dw_suggestions")
