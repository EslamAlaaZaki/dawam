"""Mapping suggestions, mapping provenance, no tombstones, and close the pending mapping-draft
Change Sets (#680).

An AI mapping draft no longer ends in a Change Set: a Core or Mart run writes one
``mapping_suggestions`` row per change, which an owner or editor accepts or rejects in
Mappings > Suggested. ``table_mappings``, ``mapping_branches`` and ``column_mappings`` gain
provenance (``generated``: what the AI last wrote; ``edited_fields``: what a member changed by
hand since), so a later draft can tell a change from a conflict. Every open item of a pending
mapping-draft Change Set (scope kind ``mapping_draft``) is rejected and the Change Set takes the
status its items imply. ``tombstones`` goes: nothing remembers a deleted object any more.

Revision ID: c4e8b2a7d391
Revises: a7d3e9c1b542
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8b2a7d391"
down_revision: str | Sequence[str] | None = "a7d3e9c1b542"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REASON = (
    "Mapping drafts no longer end in a Change Set: press Draft Core mappings or Draft Mart "
    "mappings and accept or reject each suggestion in Mappings > Suggested."
)
PROVENANCE = ("table_mappings", "mapping_branches", "column_mappings")


def upgrade() -> None:
    op.create_table(
        "mapping_suggestions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("data_warehouse_id", sa.Uuid(), nullable=False),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("table_id", sa.Uuid(), nullable=False),
        sa.Column("table_name", sa.String(length=128), nullable=False),
        sa.Column("branch_name", sa.String(length=128), nullable=True),
        sa.Column("column_name", sa.String(length=128), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("base_values", sa.JSON(), nullable=True),
        sa.Column("depends_on", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("layer IN ('core', 'mart')", name=op.f("ck_mapping_suggestions_layer")),
        sa.CheckConstraint(
            "kind IN ('branch', 'mapping', 'rule', 'change', 'conflict')",
            name=op.f("ck_mapping_suggestions_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["data_warehouse_id"],
            ["data_warehouses.id"],
            name=op.f("fk_mapping_suggestions_data_warehouse_id_data_warehouses"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mapping_suggestions")),
    )
    op.create_index(
        "ix_mapping_suggestions_layer",
        "mapping_suggestions",
        ["data_warehouse_id", "layer"],
        unique=False,
    )
    op.create_index(
        op.f("ix_mapping_suggestions_table_id"), "mapping_suggestions", ["table_id"], unique=False
    )
    for table in PROVENANCE:
        op.add_column(
            table,
            sa.Column("edited_fields", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        )
        op.add_column(table, sa.Column("generated", sa.JSON(), nullable=True))

    op.drop_index("uq_tombstones_staging_source", table_name="tombstones")
    op.drop_index(op.f("ix_tombstones_data_warehouse_id"), table_name="tombstones")
    op.drop_table("tombstones")

    op.execute(
        sa.text(
            "UPDATE change_set_items SET status = 'rejected', status_reason = :reason "
            "WHERE status IN ('pending', 'needs_owner') AND change_set_id IN ("
            "SELECT id FROM change_sets WHERE scope->>'kind' = 'mapping_draft')"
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
        WHERE cs.status = 'pending' AND cs.scope->>'kind' = 'mapping_draft'
        """
    )


def downgrade() -> None:
    """The closed Change Sets are not reopened and no tombstone comes back: the paths that
    used them are gone."""
    op.create_table(
        "tombstones",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("data_warehouse_id", sa.Uuid(), nullable=False),
        sa.Column("object_type", sa.String(16), nullable=False),
        sa.Column("generation_key", sa.String(128), nullable=True),
        sa.Column("src_object_id", sa.Uuid(), nullable=True),
        sa.Column("deleted_by", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.String(length=300), nullable=True),
        sa.ForeignKeyConstraint(["data_warehouse_id"], ["data_warehouses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["deleted_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_tombstones_data_warehouse_id"), "tombstones", ["data_warehouse_id"])
    op.create_index(
        "uq_tombstones_staging_source",
        "tombstones",
        ["data_warehouse_id", "src_object_id"],
        unique=True,
        postgresql_where=sa.text("object_type = 'staging_table'"),
    )
    for table in PROVENANCE:
        op.drop_column(table, "generated")
        op.drop_column(table, "edited_fields")
    op.drop_index(op.f("ix_mapping_suggestions_table_id"), table_name="mapping_suggestions")
    op.drop_index("ix_mapping_suggestions_layer", table_name="mapping_suggestions")
    op.drop_table("mapping_suggestions")
