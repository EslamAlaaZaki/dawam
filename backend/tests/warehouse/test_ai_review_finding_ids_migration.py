"""Every stored AI review finding gets an id of its own, so a member can dismiss it."""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from alembic import command

from dawam.platform.migrations import alembic_config

BEFORE = "e7b2c4d8f915"
AFTER = "f2c8d4a6b913"


def test_each_finding_gets_its_own_id_and_keeps_its_fields(monkeypatch, fresh_database_url):
    monkeypatch.setenv("DAWAM_DATABASE_URL", fresh_database_url)
    command.upgrade(alembic_config(), BEFORE)
    review = uuid.uuid4()
    old = [
        {"title": "Grain is ambiguous", "severity": "high", "area": "core"},
        {"title": "No owner", "severity": "low", "area": "kpis"},
    ]
    engine = sa.create_engine(fresh_database_url)
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("SET LOCAL session_replication_role = replica"))  # no warehouse
            conn.execute(
                sa.text(
                    "INSERT INTO ai_evaluations (id, data_warehouse_id, area_scores, findings, "
                    "tables_read, kpis_read, truncated, created_at) "
                    "VALUES (:id, :dw, '{}', CAST(:findings AS json), 1, 1, false, now())"
                ),
                {"id": review, "dw": uuid.uuid4(), "findings": json.dumps(old)},
            )

        command.upgrade(alembic_config(), AFTER)

        with engine.connect() as conn:
            stored = conn.execute(
                sa.text("SELECT findings FROM ai_evaluations WHERE id = :id"), {"id": review}
            ).scalar_one()
        assert [{k: v for k, v in f.items() if k != "id"} for f in stored] == old
        ids = [uuid.UUID(f["id"]) for f in stored]
        assert len(set(ids)) == 2
    finally:
        engine.dispose()
