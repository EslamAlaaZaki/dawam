"""Source changes replace the staging sync and "drop removed" Change Sets (#724).

A new Snapshot now lists what it changed in Staging > Mappings > Source changes
(``staging_source_changes``), where each row is accepted or rejected. Pending ``sync``
Change Sets (the drop-removed ones had that origin too) could no longer be accepted, so
they go, with the ``sync_alert`` notifications that linked to them. Staging no longer holds
removed objects: the DW ``source_removed`` flags are cleared, and the next Snapshot lists
those objects as Removed rows.

Revision ID: a9c6e2f4b370
Revises: f8b5d1e3a269
Create Date: 2026-12-19 09:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a9c6e2f4b370"
down_revision: str | Sequence[str] | None = "f8b5d1e3a269"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = (
    "'new_table', 'new_column', 'removed_table', 'removed_column', 'retyped', "
    "'now_nullable', 'now_not_null', 'renamed'"
)


def _status_check(statuses: str) -> None:
    for table in ("dw_tables", "dw_columns"):
        op.drop_constraint(op.f(f"ck_{table}_status"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_status"), table, f"status IN ({statuses})")


def upgrade() -> None:
    # The items go with them (``change_set_items.change_set_id`` cascades).
    op.execute("DELETE FROM change_sets WHERE status = 'pending' AND origin = 'sync'")
    op.execute("DELETE FROM notifications WHERE kind = 'sync_alert'")
    op.execute("UPDATE dw_tables SET status = 'present' WHERE status = 'source_removed'")
    op.execute("UPDATE dw_columns SET status = 'present' WHERE status = 'source_removed'")
    _status_check("'present', 'deleted'")
    op.create_table(
        "staging_source_changes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("data_warehouse_id", sa.Uuid(), nullable=False),
        sa.Column("source_system_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("source_table_id", sa.Uuid(), nullable=False),
        sa.Column("source_column_id", sa.Uuid(), nullable=True),
        sa.Column("dw_table_id", sa.Uuid(), nullable=True),
        sa.Column("dw_column_id", sa.Uuid(), nullable=True),
        sa.Column("object_label", sa.String(length=300), nullable=False),
        sa.Column("before", sa.String(length=300), nullable=True),
        sa.Column("after", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"kind IN ({KINDS})", name=op.f("ck_staging_source_changes_kind")),
        sa.CheckConstraint(
            "status IN ('waiting', 'rejected')", name=op.f("ck_staging_source_changes_status")
        ),
        sa.ForeignKeyConstraint(
            ["data_warehouse_id"],
            ["data_warehouses.id"],
            name=op.f("fk_staging_source_changes_data_warehouse_id_data_warehouses"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dw_table_id"],
            ["dw_tables.id"],
            name=op.f("fk_staging_source_changes_dw_table_id_dw_tables"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dw_column_id"],
            ["dw_columns.id"],
            name=op.f("fk_staging_source_changes_dw_column_id_dw_columns"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_staging_source_changes")),
    )
    op.create_index(
        "ix_staging_source_changes_system",
        "staging_source_changes",
        ["data_warehouse_id", "source_system_id"],
    )
    op.create_index(
        op.f("ix_staging_source_changes_dw_table_id"), "staging_source_changes", ["dw_table_id"]
    )
    op.create_index(
        op.f("ix_staging_source_changes_dw_column_id"), "staging_source_changes", ["dw_column_id"]
    )


def downgrade() -> None:
    # Deleted Change Sets and cleared flags are not restored.
    op.drop_table("staging_source_changes")
    _status_check("'present', 'source_removed', 'deleted'")
