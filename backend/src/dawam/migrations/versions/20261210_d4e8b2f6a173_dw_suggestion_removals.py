"""DW suggestions may remove a table, a column or an index (#702).

Revision ID: d4e8b2f6a173
Revises: c1d5a7e3f428
Create Date: 2026-12-10 09:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d4e8b2f6a173"
down_revision: str | Sequence[str] | None = "c1d5a7e3f428"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = "'table', 'date', 'column', 'index', 'change', 'conflict', 'remove'"
OLD_KINDS = "'table', 'date', 'column', 'index', 'change', 'conflict'"


def _checks(kinds: str, operations: str) -> None:
    op.drop_constraint(op.f("ck_dw_suggestions_kind"), "dw_suggestions", type_="check")
    op.create_check_constraint(
        op.f("ck_dw_suggestions_kind"), "dw_suggestions", f"kind IN ({kinds})"
    )
    op.drop_constraint(op.f("ck_dw_suggestions_operation"), "dw_suggestions", type_="check")
    op.create_check_constraint(
        op.f("ck_dw_suggestions_operation"), "dw_suggestions", f"operation IN ({operations})"
    )


def upgrade() -> None:
    _checks(KINDS, "'create', 'update', 'delete'")


def downgrade() -> None:
    op.execute("DELETE FROM dw_suggestions WHERE kind = 'remove'")
    _checks(OLD_KINDS, "'create', 'update'")
