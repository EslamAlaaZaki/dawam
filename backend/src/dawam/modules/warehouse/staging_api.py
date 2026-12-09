"""``/api/v1/workspaces/{id}/data-warehouse/staging``: generate the Staging Layer (spec §6.7),
take or refuse the Source changes a new Snapshot lists, and hash an accepted PII column in
its staging mapping (spec §6.12, story 138).

Handlers only translate HTTP to ``StagingService``, ``SourceChangesService`` and
``PiiHashingService`` calls; the services authorize every call through the workspaces
policy, so no handler looks at roles.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.workspaces import WorkspaceService

from .model_api import (
    ColumnRole,
    DownstreamItemOut,
    DwDataType,
    NamingViolation,
    ReviewFlag,
)
from .pii_hashing import PiiHashingService
from .source_changes import SourceChangesService
from .staging_mappings import StagingMappingsService
from .staging_service import StagingService

router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse/staging", tags=["data-warehouse-staging"]
)


def staging_service(request: Request) -> StagingService:
    state = request.app.state
    clock = state.services.clock
    return StagingService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=clock), clock=clock
    )


StagingServiceDep = Annotated[StagingService, Depends(staging_service)]


def pii_hashing_service(request: Request) -> PiiHashingService:
    state = request.app.state
    clock = state.services.clock
    return PiiHashingService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=clock), clock=clock
    )


PiiHashingServiceDep = Annotated[PiiHashingService, Depends(pii_hashing_service)]


def staging_mappings_service(request: Request) -> StagingMappingsService:
    state = request.app.state
    return StagingMappingsService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=state.services.clock)
    )


StagingMappingsServiceDep = Annotated[StagingMappingsService, Depends(staging_mappings_service)]


class StagingFlag(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    table_id: uuid.UUID
    table_name: str
    column_name: str | None = Field(description="Null for a flag on the table itself.")
    code: str = Field(
        description="`placeholder`, `truncated`, `collision`, `lossy_type` or `fallback_type`."
    )
    message: str


class StagingResult(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tables_created: int
    columns_created: int = Field(description="Including the audit columns.")
    tables_existing: int = Field(
        description="Source tables that already had a Staging Table; left as they are."
    )
    flags: list[StagingFlag] = Field(description="What to review, for the tables just created.")


@router.post("/generate", operation_id="generateStaging")
def generate_staging(
    workspace_id: uuid.UUID, user: CurrentUser, staging: StagingServiceDep, request: Request
) -> StagingResult:
    """Generate the Staging Layer from the Source Schema (owners and editors; software,
    no AI): one Staging Table per source base table (and per view opted in), named
    `stg_<system code>_<database schema>_<table>`, with translated column types, the audit
    columns, and `direct` mappings and lineage from the source. Names and types that needed
    a placeholder, a hash suffix or a lossy translation are flagged for review. Running it
    again adds only what is new. Source changes rows it makes obsolete (a New table it just
    created) are listed again. 404 `not_set_up` before the Data Warehouse is set up."""
    result = StagingResult.model_validate(staging.generate(user, workspace_id))
    source_changes_service(request).refresh_stale(workspace_id)
    return result


class StagingColumnMappingRequest(BaseModel):
    mapping_type: Literal["direct", "hashed"] = Field(
        description="`hashed` for a column whose source column is accepted PII; `direct` "
        "undoes it. There is no salt field: the salt is supplied at load time."
    )
    version: int = Field(description="The mapping's `version` you last saw.")


class StagingColumnMapping(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    column_id: uuid.UUID
    column_name: str
    mapping_type: Literal["direct", "hashed"]
    sql_expression: str = Field(
        description="In the target dialect; a hashed one reads the salt from `:pii_salt`."
    )
    version: int


@router.get("/columns/{dw_column_id}/mapping", operation_id="getStagingColumnMapping")
def get_staging_column_mapping(
    workspace_id: uuid.UUID,
    dw_column_id: uuid.UUID,
    user: CurrentUser,
    hashing: PiiHashingServiceDep,
) -> StagingColumnMapping:
    """A staging column's mapping from its source column (any member): `direct`, or `hashed`
    for an accepted PII column. 404 `not_found` for anything but a source-fed staging column."""
    return StagingColumnMapping.model_validate(
        hashing.get_staging_mapping(user, workspace_id, dw_column_id)
    )


@router.put("/columns/{dw_column_id}/mapping", operation_id="setStagingColumnMapping")
def set_staging_column_mapping(
    workspace_id: uuid.UUID,
    dw_column_id: uuid.UUID,
    body: StagingColumnMappingRequest,
    user: CurrentUser,
    hashing: PiiHashingServiceDep,
) -> StagingColumnMapping:
    """Hash an accepted PII column in its staging mapping, or map it `direct` again (owners
    and editors). A hashed mapping is a salted SHA-256 of the source column with a
    `:pii_salt` placeholder; the salt is never stored. The column and everything downstream
    stay PII-derived and are marked pseudonymised in the PII view. 404 `not_found` for
    anything but a staging column fed by a source column; 422 `invalid_mapping` to hash a
    column that is not accepted PII; 409 `version_conflict`."""
    return StagingColumnMapping.model_validate(
        hashing.set_staging_mapping(
            user,
            workspace_id,
            dw_column_id,
            mapping_type=body.mapping_type,
            version=body.version,
        )
    )


class StagingMappingListColumn(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    column_id: uuid.UUID
    column_name: str
    data_type: DwDataType
    is_system: bool = Field(description="An audit column: DAWAM's, with no source column.")
    role: ColumnRole
    review_flags: list[ReviewFlag]
    mapping_type: Literal["direct", "hashed", "system"] = Field(
        description="`system` for an audit column."
    )
    source_column_name: str | None = Field(description="Null for an audit column.")
    source_data_type: str | None = Field(
        description="The source column's data type as extracted; null for an audit column."
    )
    source_type: DwDataType | None = Field(
        description="The source column's type translated for the platform: what the Staging "
        "type must be able to hold; null for an audit column."
    )
    is_pii: bool = Field(
        description="Its source column is accepted PII: it can be switched between `direct` "
        "and `hashed` (`PUT .../staging/columns/{id}/mapping`)."
    )
    mapping_version: int | None = Field(
        description="The mapping's version, to send when switching it; null without a mapping."
    )
    is_nullable: bool
    version: int = Field(description="The column's version, to send when editing it.")
    edited_fields: list[str] = Field(
        description="The fields a user overrode (`name`, `data_type`, `is_nullable`)."
    )
    naming_violations: list[NamingViolation] = Field(
        description="Staging's naming convention this name breaks (a warning)."
    )


class StagingMappingListTable(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    table_id: uuid.UUID
    table_name: str
    review_flags: list[ReviewFlag]
    system_id: uuid.UUID | None = Field(description="The Source System; null if it is gone.")
    system_name: str | None
    system_code: str | None
    source_db_schema: str | None = Field(description="The source table's database schema.")
    source_table_name: str | None
    columns: list[StagingMappingListColumn] = Field(description="By ordinal.")
    version: int = Field(description="The table's version, to send when renaming it.")
    edited_fields: list[str] = Field(description="The fields a user overrode (`name`).")
    naming_violations: list[NamingViolation] = Field(
        description="Staging's naming convention the table name breaks (a warning)."
    )


class StagingMappingTotals(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tables: int
    columns: int
    direct: int
    hashed: int
    audit: int
    to_review: int = Field(
        description="Columns with an unresolved review flag (editing the flagged field "
        "resolves it) or a naming violation, plus tables with a naming "
        "violation."
    )
    pii: int = Field(description="Columns whose source column is accepted PII.")
    identifier_limit: int = Field(
        description="The longest table or column name, in bytes, on the target platform."
    )


class StagingMappingList(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tables: list[StagingMappingListTable] = Field(description="Ordered by table name.")
    totals: StagingMappingTotals = Field(description="For the whole Layer.")


@router.get("/mappings", operation_id="listStagingMappings")
def list_staging_mappings(
    workspace_id: uuid.UUID, user: CurrentUser, mappings: StagingMappingsServiceDep
) -> StagingMappingList:
    """Every Staging Table with its columns, each column's mapping (`direct`, `hashed`, or
    `system` for an audit column), the source column it reads (name and data type), review
    and review flags, plus totals for the Layer (any member). Empty before the Data Warehouse
    is set up."""
    return StagingMappingList.model_validate(mappings.read(user, workspace_id))


def source_changes_service(request: Request) -> SourceChangesService:
    state = request.app.state
    clock = state.services.clock
    return SourceChangesService(
        state.engine,
        workspaces=WorkspaceService(state.engine, clock=clock),
        clock=clock,
        downstream=getattr(state, "downstream", None),
    )


SourceChangesServiceDep = Annotated[SourceChangesService, Depends(source_changes_service)]

SourceChangeKind = Literal[
    "new_table",
    "new_column",
    "removed_table",
    "removed_column",
    "retyped",
    "now_nullable",
    "now_not_null",
    "renamed",
]


class SourceChangeReach(BaseModel):
    core: int
    mart: int
    kpi: int


class SourceChange(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_system_id: uuid.UUID
    system_name: str
    system_code: str
    snapshot_id: uuid.UUID = Field(description="The Snapshot that listed it: the latest one.")
    snapshot_taken_at: datetime
    kind: SourceChangeKind = Field(
        description="`renamed` is a column whose source column, or a table whose source "
        "table, was renamed (a rename confirmed on the Source schema); a table's has no "
        "column ids."
    )
    object_label: str = Field(description="The Staging object: `table` or `table.column`.")
    before: str | None = Field(description="What Staging has now; null for an addition.")
    after: str | None = Field(description="What the source has now; null for a removal.")
    source_table_id: uuid.UUID
    source_schema: str = Field(
        description="The source table's database schema: a removed table can be marked as "
        "renamed to a new table of the same Source System and schema."
    )
    source_column_id: uuid.UUID | None
    dw_table_id: uuid.UUID | None = Field(description="The Staging Table; null for a new one.")
    dw_column_id: uuid.UUID | None
    reaches: SourceChangeReach = Field(
        description="What the list's Reaches column counts, for every row at once: the Core "
        "and Mart columns that read it (through direct copies up the chain) and, for a removal "
        "or a rename, the KPIs linked to them. The impact gives the exact list."
    )


class SourceChangeList(BaseModel):
    items: list[SourceChange] = Field(
        description="The rows waiting, by Source System, in the source's order."
    )


MAX_CHANGE_IDS = 5000
"""How many rows one request may name (impact, accept, reject)."""


class SourceChangeIds(BaseModel):
    change_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_CHANGE_IDS)


class SourceChangeDecision(BaseModel):
    decided: int = Field(description="How many rows were accepted or rejected.")


class SourceChangeImpact(BaseModel):
    items: list[DownstreamItemOut] = Field(
        description="By Layer, upstream first: the rows' own change in Staging, then what it "
        "reaches in Core, Mart and the KPIs."
    )


class MarkRenameRequest(BaseModel):
    new_change_id: uuid.UUID = Field(
        description="The New column row of the same table that is the removed column's new name."
    )


@router.get("/source-changes", operation_id="listSourceChanges")
def list_source_changes(
    workspace_id: uuid.UUID, user: CurrentUser, changes: SourceChangesServiceDep
) -> SourceChangeList:
    """What each Source System's latest Snapshot changed that Staging has not taken yet
    (any member). A new Snapshot never changes Staging by itself: it lists its changes here,
    replacing that system's rows still waiting."""
    return SourceChangeList(
        items=[SourceChange.model_validate(c) for c in changes.list_changes(user, workspace_id)]
    )


@router.post("/source-changes/impact", operation_id="getSourceChangesImpact")
def source_changes_impact(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    changes: SourceChangesServiceDep,
    body: SourceChangeIds,
) -> SourceChangeImpact:
    """What accepting the rows does, by Layer (any member; nothing changes): in Staging, and
    what it reaches in Core, Mart and the KPIs, computed now from the model as it is. Never
    stored, so it is what Accept does. A POST so a large selection fits. 404 `not_found` for
    a row that is not waiting."""
    ids = body.change_ids
    return SourceChangeImpact(
        items=[
            DownstreamItemOut(
                layer=i.layer,  # type: ignore[arg-type]
                action=i.action,
                object_type=i.object_type,  # type: ignore[arg-type]
                object_id=i.object_id,
                label=i.label,
                reason=i.reason,
            )
            for i in changes.impact(user, workspace_id, ids)
        ]
    )


@router.post("/source-changes/accept", operation_id="acceptSourceChanges")
def accept_source_changes(
    workspace_id: uuid.UUID,
    body: SourceChangeIds,
    user: CurrentUser,
    changes: SourceChangesServiceDep,
) -> SourceChangeDecision:
    """Accept rows (owners and editors): each is applied in Staging and, at once, in every
    Layer and KPI it reaches (a removal deletes direct copies up the chain, unmaps what
    derives from it and makes the KPIs based on it Not linked). Nothing is left to review.
    404 `not_found` for a row that is not waiting."""
    return SourceChangeDecision(decided=changes.accept(user, workspace_id, body.change_ids))


@router.post("/source-changes/reject", operation_id="rejectSourceChanges")
def reject_source_changes(
    workspace_id: uuid.UUID,
    body: SourceChangeIds,
    user: CurrentUser,
    changes: SourceChangesServiceDep,
) -> SourceChangeDecision:
    """Reject rows (owners and editors): Staging stays as it is (a renamed column's load SQL
    is still fixed). The next Snapshot lists them again if the source still differs. 404
    `not_found` for a row that is not waiting."""
    return SourceChangeDecision(decided=changes.reject(user, workspace_id, body.change_ids))


@router.post(
    "/source-changes/{change_id}/rename", operation_id="markSourceChangeRename", status_code=204
)
def mark_source_change_rename(
    workspace_id: uuid.UUID,
    change_id: uuid.UUID,
    body: MarkRenameRequest,
    user: CurrentUser,
    changes: SourceChangesServiceDep,
) -> Response:
    """Mark a Removed column row as renamed to a New column row of the same table (owners
    and editors): the rename is confirmed on the Source schema and the two rows become one
    Renamed row. 422 `invalid_rename` for another pair; 409 `rename_conflict` when the
    Source schema refuses it; 404 `not_found`."""
    changes.mark_rename(user, workspace_id, change_id, body.new_change_id)
    return Response(status_code=204)
