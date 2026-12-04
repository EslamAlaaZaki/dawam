"""Remove Layer and KPI approval, the score gate and the distinct-approver setting (#694).

DAWAM is a design workspace: whoever has edit permission edits, with no sign-off. The
``layer_approvals`` and ``score_gates`` tables, ``workspaces.require_distinct_approver`` and
``kpis.status`` go. The downgrade brings the structures back empty: Layers return to draft
(a missing ``layer_approvals`` row), no gate is set, and every KPI is ``draft``; the approvals
and gates dropped here are not recovered.

Revision ID: d5a9c3e7b182
Revises: c4e8b2a7d391
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5a9c3e7b182"
down_revision: str | Sequence[str] | None = "c4e8b2a7d391"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("score_gates")
    op.drop_table("layer_approvals")
    op.drop_column("workspaces", "require_distinct_approver")
    op.drop_constraint(op.f("ck_kpis_status"), "kpis", type_="check")
    op.drop_column("kpis", "status")


def downgrade() -> None:
    op.add_column(
        "kpis",
        sa.Column("status", sa.String(length=16), server_default="draft", nullable=False),
    )
    op.alter_column("kpis", "status", server_default=None)
    op.create_check_constraint(
        op.f("ck_kpis_status"), "kpis", "status IN ('draft', 'in_review', 'approved')"
    )
    op.add_column(
        "workspaces",
        sa.Column(
            "require_distinct_approver", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
    op.create_table(
        "layer_approvals",
        sa.Column("data_warehouse_id", sa.Uuid(), nullable=False),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_editor_id", sa.Uuid(), nullable=True),
        sa.Column("last_edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("layer IN ('core', 'mart')", name=op.f("ck_layer_approvals_layer")),
        sa.CheckConstraint(
            "status IN ('draft', 'in_review', 'approved')", name=op.f("ck_layer_approvals_status")
        ),
        sa.ForeignKeyConstraint(
            ["data_warehouse_id"],
            ["data_warehouses.id"],
            name=op.f("fk_layer_approvals_data_warehouse_id_data_warehouses"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["approved_by"],
            ["users.id"],
            name=op.f("fk_layer_approvals_approved_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["last_editor_id"],
            ["users.id"],
            name=op.f("fk_layer_approvals_last_editor_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("data_warehouse_id", "layer", name=op.f("pk_layer_approvals")),
    )
    op.create_table(
        "score_gates",
        sa.Column("data_warehouse_id", sa.Uuid(), nullable=False),
        sa.Column("layer", sa.String(length=16), nullable=False),
        sa.Column("min_score", sa.Float(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("layer IN ('core', 'mart')", name=op.f("ck_score_gates_layer")),
        sa.CheckConstraint(
            "min_score >= 0 AND min_score <= 100", name=op.f("ck_score_gates_min_score")
        ),
        sa.ForeignKeyConstraint(
            ["data_warehouse_id"],
            ["data_warehouses.id"],
            name=op.f("fk_score_gates_data_warehouse_id_data_warehouses"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_score_gates_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("data_warehouse_id", "layer", name=op.f("pk_score_gates")),
    )
