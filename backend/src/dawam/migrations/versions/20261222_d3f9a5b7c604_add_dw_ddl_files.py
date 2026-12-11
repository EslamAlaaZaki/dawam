"""add dw ddl files: one rerunnable DDL file per DW table, kept up to date with the model.

Revision ID: d3f9a5b7c604
Revises: c2e8f4a6b593
Create Date: 2026-12-22 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d3f9a5b7c604"
down_revision: str | Sequence[str] | None = "c2e8f4a6b593"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dw_ddl_files",
        sa.Column("table_id", sa.Uuid(), nullable=False),
        sa.Column("data_warehouse_id", sa.Uuid(), nullable=False),
        sa.Column("path", sa.String(length=300), nullable=False),
        sa.Column("lines", sa.JSON(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["data_warehouse_id"],
            ["data_warehouses.id"],
            name=op.f("fk_dw_ddl_files_data_warehouse_id_data_warehouses"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["table_id"],
            ["dw_tables.id"],
            name=op.f("fk_dw_ddl_files_table_id_dw_tables"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("table_id", name=op.f("pk_dw_ddl_files")),
    )
    op.create_index(
        op.f("ix_dw_ddl_files_data_warehouse_id"),
        "dw_ddl_files",
        ["data_warehouse_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_dw_ddl_files_data_warehouse_id"), table_name="dw_ddl_files")
    op.drop_table("dw_ddl_files")
