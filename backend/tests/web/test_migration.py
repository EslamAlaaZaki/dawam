"""Old installations keep their implicit backup when search order becomes explicit."""

import pytest
import sqlalchemy as sa
from alembic import command

from dawam.platform.migrations import alembic_config


@pytest.mark.parametrize(
    ("first", "backup"), [("langsearch", "searxng"), ("searxng", "langsearch")]
)
def test_search_order_upgrade_and_downgrade(monkeypatch, fresh_database_url, first, backup):
    monkeypatch.setenv("DAWAM_DATABASE_URL", fresh_database_url)
    before = "c52f7a38db14"
    command.upgrade(alembic_config(), before)
    engine = sa.create_engine(fresh_database_url)
    try:
        with engine.begin() as db:
            db.execute(
                sa.text(
                    "INSERT INTO web_search_providers (kind,base_url,created_at,updated_at)"
                    " VALUES (:kind,'https://example.org',now(),now())"
                ),
                [{"kind": first}, {"kind": backup}],
            )
            db.execute(
                sa.text("INSERT INTO web_settings VALUES (1,true,:first,'searxng',now())"),
                {"first": first},
            )
        command.upgrade(alembic_config(), "e9ac7b03d612")
        with engine.connect() as db:
            row = db.execute(sa.text("SELECT * FROM web_settings")).one()
            assert row.normal_provider == first and row.normal_backups == [backup]
            assert row.internal_provider == "searxng" and row.internal_backups == []
            assert db.scalars(
                sa.text("SELECT kind FROM web_search_providers WHERE internal")
            ).all() == ["searxng"]
        command.upgrade(alembic_config(), "d50f86cb7149")
        with engine.connect() as db:
            row = db.execute(sa.text("SELECT * FROM web_settings")).one()
            assert row.normal_readers == ["builtin", "crawl4ai", "jina"]
            assert row.internal_readers == ["builtin", "crawl4ai"]
            assert set(db.scalars(sa.text("SELECT kind FROM web_readers"))) == set(
                row.normal_readers
            )
            assert row.normal_provider == first and row.normal_backups == [backup]
        command.downgrade(alembic_config(), before)
        with engine.connect() as db:
            assert db.scalar(sa.text("SELECT normal_provider FROM web_settings")) == first
    finally:
        engine.dispose()
