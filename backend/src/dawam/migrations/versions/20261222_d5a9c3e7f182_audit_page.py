"""audit page: entries keep names, carry the kind of change, and have no foreign keys.

The Audit page lists entries with an ``action``. Existing rows keep a null ``action`` (no
backfill), so the page starts from this change. ``actor_name`` and ``object_name`` keep
the names as they were, so the foreign keys to ``users`` and ``workspaces`` go: deleting
a Workspace deletes its entries in code.

Revision ID: d5a9c3e7f182
Revises: c2e8f4a6b593
Create Date: 2026-12-22 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d5a9c3e7f182"
down_revision: str | Sequence[str] | None = "c2e8f4a6b593"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VIA = (
    "'user', 'ai', 'regeneration', 'sync', 'propagation', 'import', "
    "'platform_change', 'system_code_change'"
)
_ACTIONS = "'add', 'rename', 'edit', 'delete', 'upload', 'accept', 'reject', 'start', 'cancel'"


def upgrade() -> None:
    op.drop_constraint(op.f("fk_audit_entries_actor_id_users"), "audit_entries", type_="foreignkey")
    op.drop_constraint(
        op.f("fk_audit_entries_workspace_id_workspaces"), "audit_entries", type_="foreignkey"
    )
    op.add_column("audit_entries", sa.Column("actor_name", sa.String(length=400), nullable=True))
    op.add_column("audit_entries", sa.Column("action", sa.String(length=16), nullable=True))
    op.add_column("audit_entries", sa.Column("object_name", sa.String(length=400), nullable=True))
    op.create_check_constraint(
        op.f("ck_audit_entries_action"), "audit_entries", f"action IN ({_ACTIONS})"
    )
    op.drop_constraint(op.f("ck_audit_entries_via"), "audit_entries", type_="check")
    op.create_check_constraint(
        op.f("ck_audit_entries_via"), "audit_entries", f"via IN ({_VIA}, 'system')"
    )
    op.create_index("ix_audit_entries_actor_id", "audit_entries", ["actor_id"])
    op.create_index("ix_audit_entries_trail", "audit_entries", ["workspace_id", "created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_audit_entries_trail", table_name="audit_entries")
    op.drop_index("ix_audit_entries_actor_id", table_name="audit_entries")
    op.execute("DELETE FROM audit_entries WHERE via = 'system'")
    op.drop_constraint(op.f("ck_audit_entries_via"), "audit_entries", type_="check")
    op.create_check_constraint(op.f("ck_audit_entries_via"), "audit_entries", f"via IN ({_VIA})")
    op.drop_constraint(op.f("ck_audit_entries_action"), "audit_entries", type_="check")
    for column in ("object_name", "action", "actor_name"):
        op.drop_column("audit_entries", column)
    op.execute("DELETE FROM audit_entries WHERE workspace_id NOT IN (SELECT id FROM workspaces)")
    op.execute(
        "UPDATE audit_entries SET actor_id = NULL "
        "WHERE actor_id IS NOT NULL AND actor_id NOT IN (SELECT id FROM users)"
    )
    op.create_foreign_key(
        op.f("fk_audit_entries_workspace_id_workspaces"),
        "audit_entries",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        op.f("fk_audit_entries_actor_id_users"),
        "audit_entries",
        "users",
        ["actor_id"],
        ["id"],
        ondelete="SET NULL",
    )
