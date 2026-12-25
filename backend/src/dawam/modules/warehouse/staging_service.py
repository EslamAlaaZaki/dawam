"""Staging generation (spec §6.7, stories 81-85).

Once the Data Warehouse is set up, DAWAM makes the Staging Layer by software, with no AI: one
Staging Table per source base table of every Source System (a view only when an editor opted
it in), named ``stg_<system code>_<database schema>_<table>``, with the source's columns in
the target platform's types plus the audit columns, and a ``direct`` mapping (and lineage
edge) from every source column to its staging column.

Generation only adds: a Source Table that already has a Staging Table is left alone (what a
later Snapshot changes waits in Source changes, see ``source_changes``). Nothing
remembers a deleted Staging Table: once it is gone for good, generation stages its Source
Table again. Every method authorizes through the workspaces policy first. The
batch is audited and recorded in the activity feed once.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.sources import StagingSourceService, StagingSystem, accepted_pii_column_ids
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .platforms import TargetPlatform
from .score_trigger import touch
from .service import NamingRules
from .staging_naming import needs_placeholder
from .staging_rows import StagingFlag, build_staging, write_rows
from .tables import (
    DataWarehouseRecord,
    DwTableRecord,
)


@dataclass(frozen=True)
class StagingResult:
    tables_created: int
    columns_created: int
    tables_existing: int
    """Source tables that already had a Staging Table and were left as they are."""
    flags: list[StagingFlag]


class StagingService:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        sources: StagingSourceService | None = None,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._sources = sources or StagingSourceService(engine)

    def generate(self, user: User, workspace_id: uuid.UUID) -> StagingResult:
        """Generate the Staging Tables not yet made (owners and editors). 404 ``not_set_up``
        before the Data Warehouse exists."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = db.scalars(
                sa.select(DataWarehouseRecord).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            ).first()
            if warehouse is None:
                raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
            staged = {
                source_id
                for (source_id,) in db.execute(
                    sa.select(DwTableRecord.source_table_id).where(
                        DwTableRecord.data_warehouse_id == warehouse.id,
                        DwTableRecord.layer == "staging",
                        DwTableRecord.source_table_id.is_not(None),
                    )
                )
            }
            taken = set(
                db.scalars(
                    sa.select(sa.func.lower(DwTableRecord.name)).where(
                        DwTableRecord.data_warehouse_id == warehouse.id,
                        DwTableRecord.layer == "staging",
                    )
                )
            )
            platform: TargetPlatform = warehouse.target_platform  # type: ignore[assignment]
            rules = NamingRules(**warehouse.naming_rules)
            warehouse_id = warehouse.id
        systems, existing = self._read(workspace_id, staged)
        try:
            with Session(self._engine) as db, db.begin():
                result = self._insert(
                    db,
                    user,
                    workspace_id,
                    warehouse_id,
                    platform,
                    (rules.load_ts_column, rules.source_system_column),
                    systems,
                    taken,
                    existing,
                )
        except IntegrityError:
            raise ApiError(
                409,
                "conflict",
                "Staging was generated at the same time by someone else. Try again.",
            ) from None
        return result

    def _read(
        self, workspace_id: uuid.UUID, staged: set[uuid.UUID]
    ) -> tuple[list[StagingSystem], int]:
        """The tables still to stage (with placeholder numbers given to their non-Latin
        names) and how many source tables already had a Staging Table."""
        found = self._sources.read(workspace_id)
        existing = sum(1 for s in found for t in s.tables if t.id in staged)
        systems = self._pending(found, staged)
        tables = [
            t.id
            for s in systems
            for t in s.tables
            if t.placeholder_no is None and needs_placeholder(t.name)
        ]
        columns = [
            c.id
            for s in systems
            for t in s.tables
            for c in t.columns
            if c.placeholder_no is None and needs_placeholder(c.name)
        ]
        if tables or columns:
            self._sources.assign_placeholders(workspace_id, tables=tables, columns=columns)
            systems = self._pending(self._sources.read(workspace_id), staged)
        return systems, existing

    @staticmethod
    def _pending(systems: list[StagingSystem], staged: set[uuid.UUID]) -> list[StagingSystem]:
        return [
            StagingSystem(s.id, s.code, s.engine, [t for t in s.tables if t.id not in staged])
            for s in systems
        ]

    def _insert(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        warehouse_id: uuid.UUID,
        platform: TargetPlatform,
        audit_names: tuple[str, str],
        systems: list[StagingSystem],
        taken: set[str],
        existing: int,
    ) -> StagingResult:
        now = self._clock()
        rows, flags = build_staging(
            user.id,
            warehouse_id,
            platform,
            audit_names,
            systems,
            taken,
            now,
            accepted_pii_column_ids(db, workspace_id),
        )
        write_rows(db, rows)
        if rows.tables:
            touch(db, "warehouse", warehouse_id)  # a bulk insert is not seen as a flush
            warehouse = db.get(DataWarehouseRecord, warehouse_id)
            assert warehouse is not None
            schema = warehouse.layer_physical_schemas.get("staging") or "staging"
            for table in rows.tables:
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    action="add",
                    entity_type="dw_table",
                    entity_id=table["id"],
                    object_name=f"{schema}.{table['name']}",
                    old=None,
                    new={"name": table["name"], "layer": "staging"},
                    at=now,
                )
            record_activity(
                db,
                workspace_id=workspace_id,
                actor_id=user.id,
                verb="staging.generated",
                object_type="data_warehouse",
                object_id=warehouse_id,
                object_label="Staging Layer",
                details={"tables": len(rows.tables), "columns": len(rows.columns)},
                at=now,
            )
        return StagingResult(len(rows.tables), len(rows.columns), existing, flags)
