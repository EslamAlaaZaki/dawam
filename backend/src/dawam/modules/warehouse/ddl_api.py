"""``/api/v1/workspaces/{id}/data-warehouse/ddl``: the DDL files, one per table, as text and as a
zip, and the owners' reset.

Handlers only translate HTTP to ``DdlService`` calls.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.workspaces import WorkspaceService

from .ddl_service import SQL_MIME, ZIP_MIME, DdlDownload, DdlService

router = APIRouter(prefix="/workspaces/{workspace_id}/data-warehouse", tags=["data-warehouse"])


def ddl_service(request: Request) -> DdlService:
    state = request.app.state
    clock = state.services.clock
    return DdlService(
        state.engine,
        workspaces=WorkspaceService(state.engine, clock=clock),
        jobs=state.services.jobs,
        clock=clock,
    )


DdlServiceDep = Annotated[DdlService, Depends(ddl_service)]


class DdlFileOut(BaseModel):
    path: str = Field(description="`<layer>/<table>.sql`, or `run-all.sql`.")
    layer: Literal["staging", "core", "mart"] | None = Field(description="Null for `run-all.sql`.")
    table: str | None = Field(description="The table's name; null for `run-all.sql`.")
    step: int | None = Field(description="Its place in the run order, from 1; null for run-all.")
    updated_at: datetime
    line_count: int


class DdlFileList(BaseModel):
    platform: Literal["postgresql", "sqlserver", "oracle", "snowflake", "bigquery"]
    items: list[DdlFileOut] = Field(
        description="`run-all.sql` first, then each table's file in run order."
    )


class DdlResetJob(BaseModel):
    job_id: uuid.UUID
    status: Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]
    created_at: datetime


def _download(download: DdlDownload) -> Response:
    return Response(
        download.data,
        media_type=download.mime,
        headers={"Content-Disposition": f'attachment; filename="{download.name}"'},
    )


@router.get("/ddl/files", operation_id="listDdlFiles")
def list_ddl_files(workspace_id: uuid.UUID, user: CurrentUser, ddl: DdlServiceDep) -> DdlFileList:
    """The DDL files in the target platform's dialect (any member): one rerunnable file per
    table, kept up to date with the model, and `run-all.sql`, every file joined in a safe
    order (Staging, then Core and Mart: dimensions, bridges, facts). 404 before the Data
    Warehouse is set up."""
    listing = ddl.list_files(user, workspace_id)
    return DdlFileList(
        platform=listing.platform,  # type: ignore[arg-type]
        items=[DdlFileOut.model_validate(f, from_attributes=True) for f in listing.files],
    )


@router.get(
    "/ddl/files/{path:path}",
    operation_id="getDdlFile",
    response_class=Response,
    responses={200: {"content": {SQL_MIME: {}}, "description": "The file."}},
)
def get_ddl_file(
    workspace_id: uuid.UUID, path: str, user: CurrentUser, ddl: DdlServiceDep
) -> Response:
    """One DDL file as `application/sql` (any member): a table's `<layer>/<table>.sql` or
    `run-all.sql`. 404 for a path that is no file."""
    return _download(ddl.file(user, workspace_id, path))


@router.get(
    "/ddl/zip",
    operation_id="downloadDdlZip",
    response_class=Response,
    responses={200: {"content": {ZIP_MIME: {}}, "description": "Every DDL file."}},
)
def download_ddl_zip(workspace_id: uuid.UUID, user: CurrentUser, ddl: DdlServiceDep) -> Response:
    """Every table's file in its Layer's folder, plus `run-all.sql`, as a zip (any member)."""
    return _download(ddl.zip(user, workspace_id))


@router.post("/ddl/reset", operation_id="resetDdlFiles", status_code=202)
def reset_ddl_files(workspace_id: uuid.UUID, user: CurrentUser, ddl: DdlServiceDep) -> DdlResetJob:
    """Rebuild every DDL file from the current design as a background job, shown in Jobs
    (owners only): the files keep only the current `CREATE`, keys, indexes, comments and
    rows, so databases older than now lose their upgrade path. 409 `ddl_reset_running`
    while a reset runs."""
    job = ddl.start_reset(user, workspace_id)
    return DdlResetJob(job_id=job.id, status=job.status, created_at=job.created_at)  # type: ignore[arg-type]
