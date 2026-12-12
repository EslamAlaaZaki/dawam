"""Direct apply finds readers through lineage edges, so a change costs what it reaches (#727).

With 1,000 tables of 20 columns in each of Staging, Core and Mart (every Core and Mart column
mapped from the Layer below, a quarter of them derived) and 300 KPI formulas, the impact of
one removal or rename is computed in under 0.5 s, and 50 removals applied together finish in
under 10 s.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.kpis.tables import KpiRecord
from dawam.modules.warehouse import StructuralChange, score_trigger
from dawam.modules.warehouse.tables import (
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    LineageEdgeRecord,
    TableMappingRecord,
)
from tests.roles import RoleClients

TABLES = 1_000
COLUMNS = 20
KPIS = 300
NOW = datetime(2030, 1, 1, tzinfo=UTC)


def _name(layer: str, i: int) -> str:
    return {"staging": "stg", "core": "dim", "mart": "mart"}[layer] + f"_{i:04d}"


@pytest.fixture
def quiet_score(roles: RoleClients, monkeypatch: pytest.MonkeyPatch) -> None:
    """No rescore on commit: outside tests it runs later, off the request, so it is not what
    these tests time; scoring 3,000 tables on the committing thread would swamp them."""
    idle = score_trigger.ScoreScheduler(lambda _: None, debounce_seconds=0)
    monkeypatch.setitem(score_trigger._SCHEDULERS, roles.app.state.engine, idle)


@pytest.fixture
def big(roles: RoleClients, quiet_score: None) -> dict[tuple[str, int, int], uuid.UUID]:
    """The column ids by (layer, table, column), with the rescore on commit off."""
    response = roles.client("editor").post(
        f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse",
        json={"target_platform": "postgresql"},
    )
    assert response.status_code == 201, response.text
    engine = roles.app.state.engine
    ids: dict[tuple[str, int, int], uuid.UUID] = {}
    tables, columns, table_mappings, mappings, edges = [], [], [], [], []
    with Session(engine) as db:
        warehouse_id = db.scalar(
            sa.select(DataWarehouseRecord.id).where(
                DataWarehouseRecord.workspace_id == roles.workspace_id
            )
        )
    for layer in ("staging", "core", "mart"):
        below = {"core": "staging", "mart": "core"}.get(layer)
        for i in range(TABLES):
            table_id = uuid.uuid4()
            tables.append(
                {
                    "id": table_id,
                    "data_warehouse_id": warehouse_id,
                    "layer": layer,
                    "name": _name(layer, i),
                    "kind": "dimension" if layer != "staging" else "staging",
                    "created_at": NOW,
                    "updated_at": NOW,
                    "version": 1,
                }
            )
            mapping_id = uuid.uuid4()
            if below:
                table_mappings.append(
                    {
                        "id": mapping_id,
                        "dw_table_id": table_id,
                        "match_keys": [],
                        "created_at": NOW,
                        "updated_at": NOW,
                        "version": 1,
                    }
                )
            for j in range(COLUMNS):
                column_id = ids[(layer, i, j)] = uuid.uuid4()
                columns.append(
                    {
                        "id": column_id,
                        "table_id": table_id,
                        "name": f"c_{j:02d}",
                        "ordinal": j + 1,
                        "data_type": {"type": "string", "length": 40},
                        "is_nullable": True,
                        "role": "attribute",
                        "created_at": NOW,
                        "updated_at": NOW,
                        "version": 1,
                    }
                )
                if not below:
                    continue
                derived = j % 4 == 3
                source = f"{_name(below, i)}.c_{j:02d}"
                record_id = uuid.uuid4()
                mappings.append(
                    {
                        "id": record_id,
                        "table_mapping_id": mapping_id,
                        "dw_column_id": column_id,
                        "mapping_type": "derived" if derived else "direct",
                        "sql_expression": f"UPPER(TRIM({source}))" if derived else source,
                        "validation": {"unparsed": False, "errors": []},
                        "updated_at": NOW,
                        "version": 1,
                    }
                )
                edges.append(
                    {
                        "id": uuid.uuid4(),
                        "kind": "value",
                        "from_type": "dw_column",
                        "from_id": ids[(below, i, j)],
                        "to_type": "dw_column",
                        "to_id": column_id,
                        "mapping_id": record_id,
                    }
                )
    kpis = [
        {
            "id": uuid.uuid4(),
            "workspace_id": roles.workspace_id,
            "name": f"KPI {k:03d}",
            "definition": "",
            "formula_text": "",
            "formula_sql": f"SELECT COUNT(DISTINCT c_01) FROM {_name('mart', k)}",
            "unit": "",
            "aggregation": "",
            "owner": "",
            "refresh_frequency": "",
            "targets": [],
            "origin": "user",
            "created_at": NOW,
            "updated_at": NOW,
            "version": 1,
        }
        for k in range(KPIS)
    ]
    with engine.begin() as connection:
        for record, rows in (
            (DwTableRecord, tables),
            (DwColumnRecord, columns),
            (TableMappingRecord, table_mappings),
            (ColumnMappingRecord, mappings),
            (LineageEdgeRecord, edges),
            (KpiRecord, kpis),
        ):
            for start in range(0, len(rows), 5_000):
                connection.execute(sa.insert(record), rows[start : start + 5_000])
        # Fresh statistics: without them PostgreSQL may plan these queries on the empty tables'
        # estimates, a slow CI runner makes that visible as minutes instead of milliseconds.
        for record in (
            DwTableRecord,
            DwColumnRecord,
            TableMappingRecord,
            ColumnMappingRecord,
            LineageEdgeRecord,
            KpiRecord,
        ):
            connection.execute(sa.text(f'ANALYZE "{record.__tablename__}"'))
    return ids


def _removed(ids, layer: str, i: int, j: int) -> StructuralChange:
    return StructuralChange("dw_column", ids[(layer, i, j)], "removed")


def test_one_change_is_planned_in_under_half_a_second(big, roles: RoleClients):
    downstream = roles.app.state.downstream
    rename = StructuralChange("dw_column", big[("staging", 500, 3)], "rename", "c_03", "c_99")
    with Session(roles.app.state.engine) as db:
        for change in (_removed(big, "staging", 500, 1), rename):
            started = time.perf_counter()
            plan = downstream.plan(db, roles.workspace_id, [change])
            elapsed = time.perf_counter() - started
            assert plan.items, change.kind
            assert elapsed < 0.5, f"{change.kind} took {elapsed:.2f} s"


def test_fifty_removals_apply_together_in_under_ten_seconds(big, roles: RoleClients):
    state = roles.app.state
    changes = [_removed(big, "core", i * 20, 1) for i in range(50)]
    with Session(state.engine) as db:
        started = time.perf_counter()
        plan = state.downstream.apply(
            db, roles.user("editor"), roles.workspace_id, changes, at=state.services.clock()
        )
        db.flush()
        elapsed = time.perf_counter() - started
        # Rolled back: the rescore a commit asks for is every edit's, not the apply's.
        db.rollback()
    assert elapsed < 10, f"took {elapsed:.2f} s"
    assert len([i for i in plan.items if i.layer == "mart" and i.action == "unmap"]) == 50
    assert (
        len([i for i in plan.items if i.action == "not_linked"]) == 15
    )  # KPIs 0, 20, ... read an unmapped copy
