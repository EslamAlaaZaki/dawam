"""The DDL files of the DW Schema (spec §6.9, story 97, ADR 0016): one rerunnable file per table,
``run-all.sql`` joining them in a safe order, the zip of them all, and the owners' reset job
that rebuilds every file from the current design."""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import Job, JobContext, JobRunner, JobService
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .ddl_files import run_all, run_order
from .ddl_sync import sync
from .tables import DataWarehouseRecord, DdlFileRecord

SQL_MIME = "application/sql"
ZIP_MIME = "application/zip"
RUN_ALL = "run-all.sql"
DDL_RESET_JOB = "ddl_reset"


@dataclass(frozen=True)
class DdlFile:
    path: str
    layer: str | None
    """``None`` for ``run-all.sql``."""
    table: str | None
    step: int | None
    """The file's place in the run order, from 1; ``None`` for ``run-all.sql``."""
    updated_at: datetime
    line_count: int


@dataclass(frozen=True)
class DdlFiles:
    platform: str
    files: list[DdlFile]
    """``run-all.sql`` first, then the tables' files in run order."""


@dataclass(frozen=True)
class DdlDownload:
    name: str
    mime: str
    data: bytes


def _line_count(text: str) -> int:
    return len(text.splitlines())


class DdlService:
    """Any member reads the files; owners reset them. The files are built from the current
    design the first time they are needed."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        jobs: JobRunner,
        clock: Clock,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._jobs = JobService(engine, runner=jobs, clock=clock)
        self._clock = clock

    def _warehouse(self, db: Session, workspace_id: uuid.UUID) -> DataWarehouseRecord:
        warehouse = db.scalars(
            sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)
        ).first()
        if warehouse is None:
            raise ApiError(404, "not_found", "The Data Warehouse is not set up yet.")
        return warehouse

    def _load(
        self, user: User, workspace_id: uuid.UUID
    ) -> tuple[str, list[DdlFileRecord], DataWarehouseRecord]:
        """The platform and the files in run order, brought up to date first."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine, expire_on_commit=False) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            sync(db, warehouse.id, now=self._clock())
            db.flush()
            records = list(
                db.scalars(
                    sa.select(DdlFileRecord)
                    .where(DdlFileRecord.data_warehouse_id == warehouse.id)
                    .execution_options(populate_existing=True)
                )
            )
        order = run_order([r.state for r in records], [str(r.table_id) for r in records])
        return warehouse.target_platform, [records[i] for i in order], warehouse

    def list_files(self, user: User, workspace_id: uuid.UUID) -> DdlFiles:
        """Every file: ``run-all.sql`` first, then each table's in run order (any member).
        404 ``not_found`` before set up."""
        platform, records, warehouse = self._load(user, workspace_id)
        joined = run_all(platform, [(r.path, r.content) for r in records])
        files = [
            DdlFile(
                path=RUN_ALL,
                layer=None,
                table=None,
                step=None,
                updated_at=max((r.updated_at for r in records), default=warehouse.set_up_at),
                line_count=_line_count(joined),
            )
        ]
        files += [
            DdlFile(
                path=r.path,
                layer=r.state["layer"],
                table=r.state["name"],
                step=step,
                updated_at=r.updated_at,
                line_count=_line_count(r.content),
            )
            for step, r in enumerate(records, start=1)
        ]
        return DdlFiles(platform=platform, files=files)

    def file(self, user: User, workspace_id: uuid.UUID, path: str) -> DdlDownload:
        """One file's text (any member). 404 ``not_found`` for a path that is no file."""
        platform, records, _ = self._load(user, workspace_id)
        if path == RUN_ALL:
            text = run_all(platform, [(r.path, r.content) for r in records])
            return DdlDownload(RUN_ALL, SQL_MIME, text.encode())
        record = next((r for r in records if r.path == path), None)
        if record is None:
            raise ApiError(404, "not_found", "There is no DDL file at this path.")
        return DdlDownload(path.rsplit("/", 1)[-1], SQL_MIME, record.content.encode())

    def zip(self, user: User, workspace_id: uuid.UUID) -> DdlDownload:
        """Every file in its Layer's folder, plus ``run-all.sql`` (any member)."""
        platform, records, _ = self._load(user, workspace_id)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(RUN_ALL, run_all(platform, [(r.path, r.content) for r in records]))
            for record in records:
                archive.writestr(record.path, record.content)
        return DdlDownload(f"ddl-{platform}.zip", ZIP_MIME, buffer.getvalue())

    # -- the reset job --------------------------------------------------------------------

    def start_reset(self, user: User, workspace_id: uuid.UUID) -> Job:
        """Queue the job that rebuilds every file from the current design, dropping the change
        lines (owners only). 404 before set up; 409 ``ddl_reset_running`` while one runs."""
        self._workspaces.authorize(user, Action.RESET_DDL, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            key = f"ddl_reset:{workspace_id}"
            db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))
            scope = {"data_warehouse_id": str(warehouse.id)}
            current = self._jobs.latest(workspace_id, DDL_RESET_JOB, scope, db=db, active=True)
            if current is not None:
                raise ApiError(
                    409,
                    "ddl_reset_running",
                    "The DDL files are already being reset.",
                    {"job_id": str(current.id)},
                )
            return self._jobs.submit(
                workspace_id,
                DDL_RESET_JOB,
                {**scope, "workspace_id": str(workspace_id)},
                title="Reset DDL files",
                created_by=user.id,
                db=db,
            )

    def run_reset(self, params: Mapping[str, Any], ctx: JobContext) -> None:
        """The ``ddl_reset`` handler: every file rebuilt from the current design."""
        with Session(self._engine) as db, db.begin():
            sync(db, uuid.UUID(params["data_warehouse_id"]), now=self._clock(), reset=True)
        ctx.progress(100)
