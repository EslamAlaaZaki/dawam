"""``.../data-warehouse/generation/{layer}``: the Generate Core layer and Generate Mart layer
buttons, and ``.../data-warehouse/tables/{id}/regenerate``: Regenerate this table, as
background jobs whose output lands in Model > Suggested (spec §6.9 "AI generation").

Handlers only translate HTTP to ``DwGenerationJobs`` calls; the service authorizes every call
through the workspaces module's policy.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.jobs import Job

from .api import AssistantServiceDep

router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse", tags=["data-warehouse-model"]
)

ModelLayer = Literal["core", "mart"]


class DwGenerationJob(BaseModel):
    job_id: uuid.UUID
    title: str = Field(description='E.g. "Generate the Core layer" or "Regenerate core.dim_x".')
    status: Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]
    error: str | None = Field(description="Why the job failed; null otherwise.")
    suggestions: int | None = Field(
        description="Suggestions the run left in Model > Suggested; null until it succeeded."
    )
    table: str | None = Field(description="A one-table run's table, as `layer.name`.")
    created_by: uuid.UUID | None
    created_at: datetime
    finished_at: datetime | None


class DwGenerationState(BaseModel):
    job: DwGenerationJob | None = Field(description="The Layer's newest run; null if none ran.")
    blocked: Literal["not_set_up", "no_model", "no_core_fact"] | None = Field(
        description="Why a run may not start now: the Data Warehouse is not set up, the "
        "Workspace has no agent model, or (Mart) Core has no fact yet. Null: it may."
    )


def _out(job: Job) -> DwGenerationJob:
    result = job.result or {}
    made = result.get("suggestions")
    table = job.title.removeprefix("Regenerate ") if job.title.startswith("Regenerate ") else None
    return DwGenerationJob(
        job_id=job.id,
        title=job.title,
        status=job.status,  # type: ignore[arg-type]  # the jobs table's CHECK values
        error=job.error,
        suggestions=made if isinstance(made, int) and job.status == "succeeded" else None,
        table=table,
        created_by=job.created_by,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


@router.get("/generation/{layer}", operation_id="getDwGeneration")
def get_dw_generation(
    workspace_id: uuid.UUID, layer: ModelLayer, user: CurrentUser, assistant: AssistantServiceDep
) -> DwGenerationState:
    """The Layer's newest generation run and whether one may start (owners and editors)."""
    state = assistant.dw_generation().status(user, workspace_id, layer)
    return DwGenerationState(
        job=_out(state.job) if state.job is not None else None,
        blocked=state.blocked,  # type: ignore[arg-type]
    )


@router.post("/generation/{layer}", operation_id="startDwGeneration", status_code=202)
def start_dw_generation(
    workspace_id: uuid.UUID, layer: ModelLayer, user: CurrentUser, assistant: AssistantServiceDep
) -> DwGenerationJob:
    """Generate the Layer with the AI, as a background job (owners and editors): its
    suggestions replace the Layer's pending ones in Model > Suggested; nothing in the model
    changes. 409 `dw_generation_unavailable` (not set up, no agent model, or Mart before Core
    has a fact); 409 `dw_generation_running` while the Layer runs already."""
    return _out(assistant.dw_generation().start(user, workspace_id, layer))


@router.post("/tables/{dw_table_id}/regenerate", operation_id="regenerateDwTable", status_code=202)
def regenerate_dw_table(
    workspace_id: uuid.UUID,
    dw_table_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> DwGenerationJob:
    """Regenerate one Core or Mart table with the AI, as a background job in its Layer's run
    slot (owners and editors): its suggestions replace only that table's pending ones. As
    starting a Layer; 422 `invalid_generation` for a table DAWAM maintains."""
    return _out(assistant.dw_generation().regenerate(user, workspace_id, str(dw_table_id)))
