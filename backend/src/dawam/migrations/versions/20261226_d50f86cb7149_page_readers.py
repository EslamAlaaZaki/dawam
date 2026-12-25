"""Register the original readers without reading deployment settings."""

import sqlalchemy as sa
from alembic import op

revision = "d50f86cb7149"
down_revision = "e9ac7b03d612"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "web_readers",
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("name", sa.String(100)),
        sa.Column("internal", sa.Boolean, nullable=False),
        sa.Column("config", sa.JSON),
        sa.Column("secret_encrypted", sa.Text),
        sa.Column("test_ok", sa.Boolean),
        sa.Column("test_error", sa.Text),
        sa.Column("last_tested_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute("""INSERT INTO web_readers(kind,base_url,internal,created_at,updated_at)
            VALUES ('builtin','',true,now(),now()),
                   ('crawl4ai','',true,now(),now()),
                   ('jina','https://r.jina.ai/{url}',false,now(),now())""")
    op.add_column(
        "web_settings",
        sa.Column(
            "normal_readers",
            sa.JSON,
            nullable=False,
            server_default='["builtin","crawl4ai","jina"]',
        ),
    )
    op.add_column(
        "web_settings",
        sa.Column(
            "internal_readers", sa.JSON, nullable=False, server_default='["builtin","crawl4ai"]'
        ),
    )


def downgrade() -> None:
    op.drop_column("web_settings", "internal_readers")
    op.drop_column("web_settings", "normal_readers")
    op.drop_table("web_readers")
