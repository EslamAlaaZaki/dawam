"""The harness resets the test database between tests: every table empty and every
sequence restarted, the schema kept."""

import uuid

import sqlalchemy as sa
from fastapi import FastAPI

from dawam.platform.clock import FakeClock
from dawam.platform.db import Base
from tests.conftest import _reset_database


def test_a_reset_empties_every_table_and_restarts_every_sequence(
    app: FastAPI, create_user, clock: FakeClock
):
    create_user()
    engine = app.state.engine
    with engine.begin() as conn:
        events = Base.metadata.tables["security_events"]
        conn.execute(
            sa.insert(events).values(id=uuid.uuid4(), event_type="test", created_at=clock())
        )
        conn.execute(sa.delete(events))  # emptied, but its sequence has advanced

    _reset_database(engine)

    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            assert conn.scalar(sa.select(sa.func.count()).select_from(table)) == 0, table.name
        assert not any(conn.scalars(sa.text("SELECT last_value IS NOT NULL FROM pg_sequences")))
