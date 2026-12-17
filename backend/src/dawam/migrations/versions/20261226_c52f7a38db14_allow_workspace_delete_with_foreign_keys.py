"""Clear DW table and KPI Source System references during Workspace deletion.

Revision ID: c52f7a38db14
Revises: b41e6f27ca03
Create Date: 2026-12-26 10:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c52f7a38db14"
down_revision: str | Sequence[str] | None = "b41e6f27ca03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace_foreign_keys(ondelete: str | None) -> None:
    dw_fk = op.f("fk_dw_columns_references_table_id_dw_tables")
    op.drop_constraint(dw_fk, "dw_columns", type_="foreignkey")
    op.create_foreign_key(
        dw_fk, "dw_columns", "dw_tables", ["references_table_id"], ["id"], ondelete=ondelete
    )

    kpi_fk = op.f("fk_kpis_source_system_id_source_systems")
    op.drop_constraint(kpi_fk, "kpis", type_="foreignkey")
    op.create_foreign_key(
        kpi_fk, "kpis", "source_systems", ["source_system_id"], ["id"], ondelete=ondelete
    )


def upgrade() -> None:
    _replace_foreign_keys("SET NULL")


def downgrade() -> None:
    _replace_foreign_keys(None)
