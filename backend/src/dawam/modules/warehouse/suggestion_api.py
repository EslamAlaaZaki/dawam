"""``/api/v1/workspaces/{id}/data-warehouse/suggestions``: the AI generator's suggestions for
the Core and Mart Layers, reviewed in Model > Suggested (spec §6.9 "AI generation").

Handlers only translate HTTP to ``DwSuggestionService`` calls; the service authorizes every
call through the workspaces policy, so no handler looks at roles.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.workspaces import WorkspaceService

from .dw_suggestions import DwSuggestion, DwSuggestionService
from .model_api import ReviewFlag

router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse/suggestions",
    tags=["data-warehouse-model"],
)


def dw_suggestion_service(request: Request) -> DwSuggestionService:
    state = request.app.state
    clock = state.services.clock
    return DwSuggestionService(
        state.engine,
        workspaces=WorkspaceService(state.engine, clock=clock),
        clock=clock,
        on_applied=getattr(state, "on_applied", None),
        downstream=getattr(state, "downstream", None),
    )


DwSuggestionServiceDep = Annotated[DwSuggestionService, Depends(dw_suggestion_service)]

ModelLayer = Literal["core", "mart"]


class SuggestedColumn(BaseModel):
    name: str
    data_type: dict[str, Any] = Field(description="`{type, length?, precision?, scale?}`.")
    role: str
    additivity: str | None
    references: str | None = Field(description="The dimension a foreign key points to.")
    role_name: str | None
    lookup: list[str] = Field(description="A Core fact FK's staging natural-key columns.")
    as_of: str | None = Field(description="An SCD2 lookup's staging date column.")
    dawam: bool = Field(description="DAWAM adds it (key, SCD2 history or audit column).")


class SuggestedIndex(BaseModel):
    name: str = Field(description="DAWAM's name for it, from the table and its columns.")
    columns: list[str] = Field(description="Its columns, in order.")
    why: str = Field(description="Why the AI suggests it; not stored on the index.")


class SuggestedTable(BaseModel):
    kind: str
    name: str
    description: str
    grain: str | None
    fact_type: str | None
    scd_type: int | None
    is_aggregate: bool
    columns: list[SuggestedColumn]
    indexes: list[SuggestedIndex] = Field(
        default_factory=list, description="Its indexes, created with it."
    )


class SuggestedChange(BaseModel):
    field: str
    current: Any = Field(description="The value now (a referenced table by its name).")
    suggested: Any = Field(description="The AI's value.")


class SuggestedRemoval(BaseModel):
    reason: str = Field(description="Why the AI removes it.")
    also_removes: list[str] = Field(
        description="What accepting removes with it: columns, indexes, foreign keys in other "
        "tables, mappings and KPI links."
    )


class DwSuggestionOut(BaseModel):
    id: uuid.UUID
    layer: ModelLayer = Field(description="The Layer whose run suggested it.")
    kind: Literal["table", "date", "column", "index", "change", "remove"] = Field(
        description="`index`: an index of an existing table; `change`: changed fields of a "
        "table or column, a rename included (fields a member edited too, see `overwrites`); "
        "`remove`: a table, column or index to remove."
    )
    position: int
    table_id: uuid.UUID
    object_layer: ModelLayer
    table_name: str
    table_exists: bool = Field(description="The table is in the model already.")
    table_kind: str
    column_name: str | None
    column_id: uuid.UUID | None = Field(
        default=None, description="The existing column a `change` or `remove` is about."
    )
    depends_on: list[uuid.UUID] = Field(
        description="Pending suggestions to accept first; rejecting one rejects this too."
    )
    table: SuggestedTable | None
    column: SuggestedColumn | None
    index: SuggestedIndex | None = Field(default=None, description="A new index.")
    changes: list[SuggestedChange]
    removal: SuggestedRemoval | None = Field(default=None, description="A removal.")
    job_id: uuid.UUID | None
    created_at: datetime | None
    out_of_date: str | None = Field(
        default=None,
        description="Why it no longer applies to the model as it is now (re-checked on every "
        "read): it can only be rejected, and accepting it is 409 `suggestion_stale`.",
    )
    overwrites: str | None = Field(
        default=None,
        description='What accepting overwrites, shown as a warning: "You edited the name after '
        'the last run" or "Made by hand". Accepting is still allowed.',
    )
    review_flags: list[ReviewFlag] = Field(
        default_factory=list, description="Review warnings on the suggestion and its columns."
    )


class DwSuggestionList(BaseModel):
    items: list[DwSuggestionOut]


class RejectedDwSuggestions(BaseModel):
    removed: list[uuid.UUID] = Field(description="The suggestion and every one that needed it.")


def _out(s: DwSuggestion) -> DwSuggestionOut:
    return DwSuggestionOut.model_validate(s, from_attributes=True)


@router.get("", operation_id="listDwSuggestions")
def list_suggestions(
    workspace_id: uuid.UUID,
    layer: ModelLayer,
    user: CurrentUser,
    suggestions: DwSuggestionServiceDep,
) -> DwSuggestionList:
    """The Layer's pending suggestions from its last runs, in order (owners and editors)."""
    return DwSuggestionList(items=[_out(s) for s in suggestions.list(user, workspace_id, layer)])


@router.post("/{suggestion_id}/accept", operation_id="acceptDwSuggestion", status_code=204)
def accept_suggestion(
    workspace_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    user: CurrentUser,
    suggestions: DwSuggestionServiceDep,
) -> None:
    """Apply one suggestion as the generator's and remove it (owners and editors). 409
    `suggestion_blocked` while a suggestion it needs is pending ("Accept core.dim_x first.");
    409 `suggestion_stale` when it is out of date; 422 when the model refuses
    it."""
    suggestions.accept(user, workspace_id, suggestion_id)


@router.post("/{suggestion_id}/reject", operation_id="rejectDwSuggestion")
def reject_suggestion(
    workspace_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    user: CurrentUser,
    suggestions: DwSuggestionServiceDep,
) -> RejectedDwSuggestions:
    """Remove one suggestion and every pending one that needs it (owners and editors).
    Nothing is remembered: a later run may suggest it again."""
    return RejectedDwSuggestions(removed=suggestions.reject(user, workspace_id, suggestion_id))
