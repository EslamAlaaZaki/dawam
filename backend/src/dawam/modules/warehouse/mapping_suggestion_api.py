"""``/api/v1/workspaces/{id}/data-warehouse/mapping-suggestions``: the AI's mapping
suggestions for the Core and Mart Layers, reviewed in Mappings > Suggested (spec §6.9 "AI
generation", story 101).

Handlers only translate HTTP to ``MappingSuggestionService`` calls; the service authorizes
every call through the workspaces policy, so no handler looks at roles.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.workspaces import WorkspaceService

from .mapping_suggestions import MappingSuggestion, MappingSuggestionService

router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse/mapping-suggestions",
    tags=["data-warehouse-mappings"],
)


def mapping_suggestion_service(request: Request) -> MappingSuggestionService:
    state = request.app.state
    clock = state.services.clock
    return MappingSuggestionService(
        state.engine,
        workspaces=WorkspaceService(state.engine, clock=clock),
        clock=clock,
        on_applied=getattr(state, "on_change_set_applied", None),
    )


MappingSuggestionServiceDep = Annotated[
    MappingSuggestionService, Depends(mapping_suggestion_service)
]

ModelLayer = Literal["core", "mart"]


class SuggestedMapping(BaseModel):
    mapping_type: str
    rule_text: str
    sql_expression: str = Field(description="In the target dialect; empty for a lookup.")
    lookup: dict[str, Any] | None = Field(
        description="A lookup's `{nk_inputs, as_of_input?, unknown_key}`."
    )


class SuggestedBranchColumn(SuggestedMapping):
    column_name: str
    data_type: dict[str, Any] = Field(description="`{type, length?, precision?, scale?}`.")


class SuggestedBranch(BaseModel):
    name: str
    driving_input: str
    joins: str
    filters: str
    group_by: str | None
    having: str | None
    columns: list[SuggestedBranchColumn] = Field(
        description="Every mappable column of the table; `unmapped` where the branch has none."
    )


class SuggestedRule(BaseModel):
    integration_rule: str | None
    match_keys: list[str]


class MappingSuggestionOut(BaseModel):
    id: uuid.UUID
    layer: ModelLayer
    kind: Literal["branch", "mapping", "rule", "change"] = Field(
        description="`branch`: a new branch with its mappings; `mapping`: an unmapped column "
        "of an existing branch; `rule`: the integration rule and match keys; `change`: a "
        "different value for a mapping or table rule (one over a member's edit says so in "
        "`overwrites`)."
    )
    position: int
    table_id: uuid.UUID
    table_name: str
    table_kind: str
    branch_count: int = Field(description="The table's branches today.")
    branch_name: str | None
    column_name: str | None = Field(description="Null for a branch or a table rule.")
    depends_on: list[uuid.UUID] = Field(
        description="Waiting suggestions to accept first; rejecting one rejects this too."
    )
    branch: SuggestedBranch | None
    mapping: SuggestedMapping | None = Field(description="The AI's mapping of the column.")
    current: dict[str, Any] | None = Field(
        description="A change: the mapping or table rule as it is now."
    )
    rule: SuggestedRule | None = Field(description="The AI's table rule.")
    job_id: uuid.UUID | None
    created_at: datetime | None
    out_of_date: str | None = Field(
        default=None,
        description="Why it no longer applies to the mappings as they are now (re-checked on "
        "every read): it can only be rejected, and accepting it is 409 `suggestion_stale`.",
    )
    overwrites: str | None = Field(
        default=None,
        description='What accepting overwrites, shown as a warning: "You edited the SQL '
        'expression after the last run" or "Made by hand". Accepting is still allowed.',
    )


class MappingSuggestionList(BaseModel):
    items: list[MappingSuggestionOut]


class RejectedMappingSuggestions(BaseModel):
    removed: list[uuid.UUID] = Field(description="The suggestion and every one that needed it.")


def _out(s: MappingSuggestion) -> MappingSuggestionOut:
    return MappingSuggestionOut.model_validate(s, from_attributes=True)


@router.get("", operation_id="listMappingSuggestions")
def list_mapping_suggestions(
    workspace_id: uuid.UUID,
    layer: ModelLayer,
    user: CurrentUser,
    suggestions: MappingSuggestionServiceDep,
) -> MappingSuggestionList:
    """The Layer's waiting mapping suggestions, in order (owners and editors)."""
    return MappingSuggestionList(
        items=[_out(s) for s in suggestions.list(user, workspace_id, layer)]
    )


@router.post("/{suggestion_id}/accept", operation_id="acceptMappingSuggestion", status_code=204)
def accept_mapping_suggestion(
    workspace_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    user: CurrentUser,
    suggestions: MappingSuggestionServiceDep,
) -> None:
    """Apply one suggestion as the AI's and remove it (owners and editors). 409
    `suggestion_blocked` while a branch it needs waits ("Accept branch x first."); 409
    `suggestion_stale` when it is out of date; 422 when a save would refuse it."""
    suggestions.accept(user, workspace_id, suggestion_id)


@router.post("/{suggestion_id}/reject", operation_id="rejectMappingSuggestion")
def reject_mapping_suggestion(
    workspace_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    user: CurrentUser,
    suggestions: MappingSuggestionServiceDep,
) -> RejectedMappingSuggestions:
    """Remove one suggestion and every waiting one that needs it (owners and editors).
    Nothing is remembered: a later run may suggest it again."""
    return RejectedMappingSuggestions(removed=suggestions.reject(user, workspace_id, suggestion_id))
