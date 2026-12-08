"""Source changes cost what they reach (#724).

With 1,000 Staging tables of 20 columns and their Core and Mart mappings (the model of the
direct-apply performance test), listing 50 rows with what each reaches takes one batch,
opening a Removed row computes its impact in under 0.5 s, and Accept selected with 50
Removed rows finishes in under 10 s.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from dawam.modules.warehouse import source_changes
from dawam.modules.warehouse.tables import DataWarehouseRecord, StagingSourceChangeRecord
from tests.propagation.test_direct_apply_performance import (  # noqa: F401 - the fixtures
    big,
    quiet_score,
)
from tests.roles import RoleClients

NOW = datetime(2030, 1, 2, tzinfo=UTC)


@pytest.fixture(autouse=True)
def sourceless(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rows below have no Source Objects behind them: the staleness check still runs
    (and is timed), but finds nothing to list again."""
    check = source_changes._stale_systems

    def stale(db, records):
        check(db, records)
        return []

    monkeypatch.setattr(source_changes, "_stale_systems", stale)


def _waiting(roles: RoleClients, ids: dict, tables: list[int]) -> list[str]:
    """A Removed column row for column 1 of each Staging table in ``tables``."""
    engine = roles.app.state.engine
    with engine.begin() as connection:
        warehouse_id = connection.scalar(
            sa.select(DataWarehouseRecord.id).where(
                DataWarehouseRecord.workspace_id == roles.workspace_id
            )
        )
        table_ids = dict(
            connection.execute(
                sa.text("select id, table_id from dw_columns where id = any(:ids)"),
                {"ids": [ids[("staging", i, 1)] for i in tables]},
            ).all()
        )
        rows = [
            {
                "id": uuid.uuid4(),
                "data_warehouse_id": warehouse_id,
                "source_system_id": uuid.uuid4(),
                "snapshot_id": uuid.uuid4(),
                "snapshot_taken_at": NOW,
                "kind": "removed_column",
                "status": "waiting",
                "source_table_id": uuid.uuid4(),
                "source_column_id": uuid.uuid4(),
                "dw_table_id": table_ids[ids[("staging", i, 1)]],
                "dw_column_id": ids[("staging", i, 1)],
                "object_label": f"stg_{i:04d}.c_01",
                "before": "string(40) null",
                "created_at": NOW,
            }
            for i in tables
        ]
        connection.execute(sa.insert(StagingSourceChangeRecord), rows)
    return [str(r["id"]) for r in rows]


def test_listing_fifty_rows_counts_what_each_reaches_in_one_batch(
    big,  # noqa: F811
    roles: RoleClients,
):
    _waiting(roles, big, [i * 20 for i in range(50)])
    client = roles.client("viewer")
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/staging/source-changes"

    started = time.perf_counter()
    response = client.get(path)
    elapsed = time.perf_counter() - started

    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert len(items) == 50
    # Column 1 is a direct copy all the way up: one Core and one Mart column each.
    assert {(i["reaches"]["core"], i["reaches"]["mart"]) for i in items} == {(1, 1)}
    assert elapsed < 1, f"took {elapsed:.2f} s"


def test_opening_a_removed_row_computes_its_impact_in_under_half_a_second(
    big,  # noqa: F811
    roles: RoleClients,
):
    [change_id] = _waiting(roles, big, [500])
    client = roles.client("viewer")
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/staging/source-changes"

    started = time.perf_counter()
    response = client.post(f"{path}/impact", json={"change_ids": [change_id]})
    elapsed = time.perf_counter() - started

    assert response.status_code == 200, response.text
    assert {i["layer"] for i in response.json()["items"]} == {"staging", "core", "mart"}
    assert elapsed < 0.5, f"took {elapsed:.2f} s"


def test_accepting_fifty_removed_rows_finishes_in_under_ten_seconds(
    big,  # noqa: F811
    roles: RoleClients,
):
    change_ids = _waiting(roles, big, [i * 20 for i in range(50)])
    client = roles.client("editor")
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/staging/source-changes"

    started = time.perf_counter()
    response = client.post(f"{path}/accept", json={"change_ids": change_ids})
    elapsed = time.perf_counter() - started

    assert response.status_code == 200, response.text
    assert response.json()["decided"] == 50
    assert elapsed < 10, f"took {elapsed:.2f} s"
