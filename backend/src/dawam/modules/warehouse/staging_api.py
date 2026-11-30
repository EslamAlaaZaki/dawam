"""``/api/v1/workspaces/{id}/data-warehouse/staging``: generate the Staging Layer (spec §6.7),
and hash an accepted PII column in its staging mapping (spec §6.12, story 138).

Handlers only translate HTTP to ``StagingService`` and ``PiiHashingService`` calls; the
services authorize every call through the workspaces policy, so no handler looks at roles.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.changesets import ChangeSetDetail, ChangeSetService, ObjectHandlers
from dawam.modules.notifications import NotificationService
from dawam.modules.workspaces import WorkspaceService

from .model_api import ColumnRole, DwDataType, NamingViolation, ReviewFlag
from .pii_hashing import PiiHashingService
from .staging_mappings import StagingMappingsService
from .staging_service import StagingService

router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse/staging", tags=["data-warehouse-staging"]
)


def staging_service(request: Request) -> StagingService:
    state = request.app.state
    clock = state.services.clock
    workspaces = WorkspaceService(state.engine, clock=clock)
    notifications = NotificationService(state.engine, clock=clock)
    return StagingService(
        state.engine,
        workspaces=workspaces,
        clock=clock,
        notifications=notifications,
        change_sets=ChangeSetService(
            state.engine,
            workspaces=workspaces,
            handlers=getattr(state, "change_set_handlers", None) or ObjectHandlers(),
            notifications=notifications,
            clock=clock,
            conversations=getattr(state, "readable_conversations", None),
        ),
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
    workspace_id: uuid.UUID, user: CurrentUser, staging: StagingServiceDep
) -> StagingResult:
    """Generate the Staging Layer from the Source Schema (owners and editors; software,
    no AI): one Staging Table per source base table (and per view opted in), named
    `stg_<system code>_<database schema>_<table>`, with translated column types, the audit
    columns, and `direct` mappings and lineage from the source. Names and types that needed
    a placeholder, a hash suffix or a lossy translation are flagged for review. Running it
    again adds only what is new. 404 `not_set_up` before the Data Warehouse is set up."""
    return StagingResult.model_validate(staging.generate(user, workspace_id))


class ProposedChangeSet(BaseModel):
    change_set_id: uuid.UUID | None = Field(
        description="The pending Change Set, to review at `/change-sets/{id}`; null when there "
        "is nothing to change."
    )
    items: int = Field(description="How many changes it proposes.")
    conflicts: int = Field(description="Items that would overwrite a field a user overrode.")


def _proposed(detail: ChangeSetDetail | None) -> ProposedChangeSet:
    if detail is None:
        return ProposedChangeSet(change_set_id=None, items=0, conflicts=0)
    return ProposedChangeSet(
        change_set_id=detail.change_set.id,
        items=len(detail.items),
        conflicts=sum(1 for i in detail.items if i.is_conflict),
    )


class SyncRequest(BaseModel):
    source_system_id: uuid.UUID


@router.post("/sync", operation_id="syncStaging")
def sync_staging(
    workspace_id: uuid.UUID, body: SyncRequest, user: CurrentUser, staging: StagingServiceDep
) -> ProposedChangeSet:
    """Propose a **sync** Change Set for one Source System from its latest Snapshot (owners
    and editors). It also runs by itself after every new Snapshot. Staging only: new tables
    and columns are created, changed columns updated, tables and columns dropped in the source
    kept and flagged `source_removed`. Tables an editor deleted are not proposed again, and a
    field a user overrode is a conflict item. Nothing changes until the Change Set is
    accepted; it replaces a pending sync of the same Source System. 404 `not_found`."""
    return _proposed(staging.sync(user, workspace_id, body.source_system_id))


@router.post("/drop-removed", operation_id="dropRemovedStaging")
def drop_removed_staging(
    workspace_id: uuid.UUID, user: CurrentUser, staging: StagingServiceDep
) -> ProposedChangeSet:
    """Propose a **drop removed** Change Set (owners and editors may ask; only an owner can
    accept its items): delete the `source_removed` staging tables and columns that no mapping
    reads. A Staging Table deleted this way keeps a Tombstone. 404 `not_set_up` before the Data
    Warehouse is set up."""
    return _proposed(staging.drop_removed(user, workspace_id))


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
    status: Literal["present", "source_removed"]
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
    status: Literal["present", "source_removed"]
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
        "resolves it), a naming violation, or `source_removed`, plus tables with a naming "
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
    flags and status, plus totals for the Layer (any member). Empty before the Data Warehouse
    is set up."""
    return StagingMappingList.model_validate(mappings.read(user, workspace_id))
