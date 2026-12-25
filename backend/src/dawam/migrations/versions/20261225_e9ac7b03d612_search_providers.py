"""Ordered search providers and custom JSON connectors."""

import sqlalchemy as sa
from alembic import op

revision = "e9ac7b03d612"
down_revision = "c52f7a38db14"
branch_labels = None
depends_on = None

PROVIDERS = "web_search_providers"


def upgrade() -> None:
    for column in ("normal_backups", "internal_backups"):
        op.add_column(
            "web_settings", sa.Column(column, sa.JSON(), nullable=False, server_default="[]")
        )
    op.add_column(PROVIDERS, sa.Column("name", sa.String(100)))
    op.add_column(
        PROVIDERS, sa.Column("internal", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column(PROVIDERS, sa.Column("config", sa.JSON()))
    op.add_column(PROVIDERS, sa.Column("test_warning", sa.Text()))
    op.execute("UPDATE web_search_providers SET internal = true WHERE kind = 'searxng'")
    # The only old internal provider was SearXNG, so it never had an eligible backup.
    op.execute("""
        UPDATE web_settings SET normal_backups = json_build_array(p.kind)
        FROM web_search_providers p
        WHERE normal_provider IN ('searxng','langsearch')
          AND p.kind IN ('searxng','langsearch') AND p.kind <> normal_provider
    """)


def downgrade() -> None:
    # Older code can only interpret the two original kinds.
    for group in ("normal", "internal"):
        op.execute(f"""
            UPDATE web_settings SET {group}_provider = NULL
            WHERE {group}_provider NOT IN ('searxng','langsearch')
        """)
        op.drop_column("web_settings", f"{group}_backups")
    op.execute("DELETE FROM web_search_providers WHERE kind NOT IN ('searxng','langsearch')")
    for column in ("test_warning", "config", "internal", "name"):
        op.drop_column(PROVIDERS, column)
