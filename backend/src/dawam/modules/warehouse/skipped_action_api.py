"""``/api/v1/workspaces/{id}/data-warehouse/skipped-actions``: what the latest DW generation,
mapping or Auto-link run skipped, with a dismiss for everyone (#702).

Handlers only translate HTTP to ``SkippedActionService`` calls; the service authorizes every
call through the workspaces policy, so no handler looks at roles.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.workspaces import WorkspaceService

from .skipped_actions import SkipLayer, SkippedAction, SkippedActionService, SkipSource

router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse/skipped-actions",
    tags=["data-warehouse-model"],
)


def skipped_action_service(request: Request) -> SkippedActionService:
    state = request.app.state
    clock = state.services.clock
    return SkippedActionService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=clock), clock=clock
    )


SkippedActionServiceDep = Annotated[SkippedActionService, Depends(skipped_action_service)]


class SkippedActionOut(BaseModel):
    action: str = Field(
        description="What was skipped, e.g. `add_table`, `update_column` or `link_kpi`."
    )
    target: str = Field(
        description="The object it targets, e.g. `core.dim_customer.email`; for Auto-link the "
        "KPI's current name."
    )
    reason: str
    created_at: datetime | None


class SkippedActionList(BaseModel):
    items: list[SkippedActionOut]


def _out(skip: SkippedAction) -> SkippedActionOut:
    return SkippedActionOut.model_validate(skip, from_attributes=True)


@router.get("", operation_id="listSkippedActions")
def list_skipped_actions(
    workspace_id: uuid.UUID,
    source: SkipSource,
    layer: SkipLayer,
    user: CurrentUser,
    skips: SkippedActionServiceDep,
) -> SkippedActionList:
    """The latest run's skipped actions, empty once dismissed. A DW generation's or a mapping
    job's (`layer` `core` or `mart`) for members who edit the DW Schema; Auto-link's (`layer`
    `kpi`) for members who edit KPIs. 422 `invalid_skipped_scope` for another pairing."""
    return SkippedActionList(items=[_out(s) for s in skips.list(user, workspace_id, source, layer)])


@router.post("/dismiss", operation_id="dismissSkippedActions", status_code=204)
def dismiss_skipped_actions(
    workspace_id: uuid.UUID,
    source: SkipSource,
    layer: SkipLayer,
    user: CurrentUser,
    skips: SkippedActionServiceDep,
) -> None:
    """Hide the list for everyone until a later run skips something. The same members and
    pairings as reading it; 422 `invalid_skipped_scope` otherwise."""
    skips.dismiss(user, workspace_id, source, layer)
