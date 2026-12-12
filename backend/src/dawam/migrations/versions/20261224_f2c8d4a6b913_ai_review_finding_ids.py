"""ai review finding ids: each stored finding gets an ``id``, so a member can dismiss it.

A dismissed finding also carries ``dismissed`` (who, when, the reason and the review it was
dismissed in) inside ``ai_evaluations.findings``; older findings have none.

Revision ID: f2c8d4a6b913
Revises: e7b2c4d8f915
Create Date: 2026-12-24 10:00:00.000000
"""

import json
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f2c8d4a6b913"
down_revision: str | Sequence[str] | None = "e7b2c4d8f915"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rewrite(change) -> None:
    db = op.get_bind()
    for review_id, findings in db.execute(sa.text("SELECT id, findings FROM ai_evaluations")):
        stored = json.loads(findings) if isinstance(findings, str) else findings
        db.execute(
            sa.text("UPDATE ai_evaluations SET findings = CAST(:findings AS json) WHERE id = :id"),
            {"id": review_id, "findings": json.dumps([change(dict(f)) for f in stored or []])},
        )


def upgrade() -> None:
    _rewrite(lambda f: {"id": str(uuid.uuid4()), **f} if not f.get("id") else f)


def downgrade() -> None:
    _rewrite(lambda f: {k: v for k, v in f.items() if k not in ("id", "dismissed")})
