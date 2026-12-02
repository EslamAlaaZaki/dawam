"""DW indexes: a Core or Mart table's non-unique indexes, and the ``index`` suggestion (#678).

``dw_indexes`` holds an index of a table (provenance like a column's) and
``dw_index_columns`` its columns in order, by column id, so a rename needs nothing.
``dw_suggestions.kind`` may now be ``index``: an index the generator suggests for an existing
table.

Revision ID: a7d3e9c1b542
Revises: f3c8a1d5e927
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d3e9c1b542"
down_revision: str | Sequence[str] | None = "f3c8a1d5e927"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = "'table', 'date', 'column', 'index', 'change', 'conflict'"
OLD_KINDS = "'table', 'date', 'column', 'change', 'conflict'"


def upgrade() -> None:
    op.create_table(
        "dw_indexes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("table_id", sa.Uuid(), nullable=False),
        sa.Column("edited_fields", sa.JSON(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("generation_key", sa.String(length=64), nullable=True),
        sa.Column("generated", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["dw_tables.id"],
            name=op.f("fk_dw_indexes_table_id_dw_tables"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dw_indexes")),
    )
    op.create_index(op.f("ix_dw_indexes_table_id"), "dw_indexes", ["table_id"], unique=False)
    op.create_table(
        "dw_index_columns",
        sa.Column("index_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("column_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["index_id"],
            ["dw_indexes.id"],
            name=op.f("fk_dw_index_columns_index_id_dw_indexes"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["column_id"],
            ["dw_columns.id"],
            name=op.f("fk_dw_index_columns_column_id_dw_columns"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("index_id", "position", name=op.f("pk_dw_index_columns")),
    )
    op.create_index(
        op.f("ix_dw_index_columns_column_id"), "dw_index_columns", ["column_id"], unique=False
    )
    op.drop_constraint(op.f("ck_dw_suggestions_kind"), "dw_suggestions", type_="check")
    op.create_check_constraint(
        op.f("ck_dw_suggestions_kind"), "dw_suggestions", f"kind IN ({KINDS})"
    )


def downgrade() -> None:
    op.execute("DELETE FROM dw_suggestions WHERE kind = 'index'")
    op.drop_constraint(op.f("ck_dw_suggestions_kind"), "dw_suggestions", type_="check")
    op.create_check_constraint(
        op.f("ck_dw_suggestions_kind"), "dw_suggestions", f"kind IN ({OLD_KINDS})"
    )
    op.drop_index(op.f("ix_dw_index_columns_column_id"), table_name="dw_index_columns")
    op.drop_table("dw_index_columns")
    op.drop_index(op.f("ix_dw_indexes_table_id"), table_name="dw_indexes")
    op.drop_table("dw_indexes")
