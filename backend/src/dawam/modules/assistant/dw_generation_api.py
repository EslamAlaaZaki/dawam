"""``.../data-warehouse/generation/{layer}``: the Generate Core layer and Generate Mart layer
buttons, as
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
    title: str = Field(description='E.g. "Generate the Core layer".')
    status: Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]
    error: str | None = Field(description="Why the job failed; null otherwise.")
    suggestions: int | None = Field(
        description="Suggestions the run left in Model > Suggested; null until it succeeded."
    )
    skipped: int | None = Field(
        default=None,
        description="Actions the run skipped (listed under Skipped); null until it succeeded.",
    )
    outcome: str | None = Field(
        default=None,
        description='The status line, e.g. "3 suggestions, 1 skipped after 2 fix rounds. 2 '
        'KPIs not covered: A, B"; null until it succeeded.',
    )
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
    return DwGenerationJob(
        job_id=job.id,
        title=job.title,
        status=job.status,  # type: ignore[arg-type]  # the jobs table's CHECK values
        error=job.error,
        suggestions=made if isinstance(made, int) and job.status == "succeeded" else None,
        skipped=result.get("skipped") if job.status == "succeeded" else None,
        outcome=result.get("outcome") if job.status == "succeeded" else None,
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
