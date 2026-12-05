"""``.../data-warehouse/mapping-drafts/{layer}``: the Draft Core mappings and Draft Mart
mappings buttons, and Redraft mappings of one table, as background jobs whose output lands in
Mappings > Suggested (spec §6.9 "AI generation", story 101).

Handlers only translate HTTP to ``MappingDraftJobs`` calls; the service authorizes every call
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
    prefix="/workspaces/{workspace_id}/data-warehouse/mapping-drafts",
    tags=["data-warehouse-mappings"],
)

ModelLayer = Literal["core", "mart"]


class MappingDraftJob(BaseModel):
    job_id: uuid.UUID
    title: str = Field(
        description='E.g. "Draft the Core mappings" or "Draft the mappings of core.dim_x".'
    )
    status: Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]
    error: str | None = Field(description="Why the job failed; null otherwise.")
    suggestions: int | None = Field(
        description="Suggestions the run left in Mappings > Suggested; null until it succeeded."
    )
    skipped: int | None = Field(
        default=None,
        description="Branches, rules or tables the run skipped (listed under Skipped); null "
        "until it succeeded.",
    )
    outcome: str | None = Field(
        default=None,
        description='The status line, e.g. "3 suggestions, 1 skipped."; null until it succeeded.',
    )
    tables: list[str] | None = Field(
        description="A table run's tables, as `layer.name`; null for the whole Layer."
    )
    done: int | None = Field(description="Tables drafted so far.")
    total: int | None = Field(description="Tables the run drafts.")
    created_by: uuid.UUID | None
    created_at: datetime
    finished_at: datetime | None


class MappingDraftState(BaseModel):
    job: MappingDraftJob | None = Field(description="The Layer's newest run; null if none ran.")
    blocked: Literal["not_set_up", "no_model", "no_tables"] | None = Field(
        description="Why a run may not start now: the Data Warehouse is not set up, the "
        "Workspace has no agent model, or the Layer has no table yet. Null: it may."
    )


class StartMappingDraft(BaseModel):
    tables: list[str] | None = Field(
        default=None,
        max_length=100,
        description="Only these tables of the Layer (ids or names); leave out for all of it.",
    )


def _int(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _out(job: Job) -> MappingDraftJob:
    result = job.result or {}
    tables = (job.params or {}).get("tables") or result.get("tables")
    return MappingDraftJob(
        job_id=job.id,
        title=job.title,
        status=job.status,  # type: ignore[arg-type]  # the jobs table's CHECK values
        error=job.error,
        suggestions=_int(result.get("suggestions")) if job.status == "succeeded" else None,
        skipped=_int(result.get("skipped")) if job.status == "succeeded" else None,
        outcome=str(result["outcome"])
        if job.status == "succeeded" and result.get("outcome")
        else None,
        tables=[str(t) for t in tables] if tables else None,
        done=_int(result.get("done")),
        total=_int(result.get("total")),
        created_by=job.created_by,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


@router.get("/{layer}", operation_id="getMappingDraft")
def get_mapping_draft(
    workspace_id: uuid.UUID, layer: ModelLayer, user: CurrentUser, assistant: AssistantServiceDep
) -> MappingDraftState:
    """The Layer's newest mapping draft run and whether one may start (owners and editors)."""
    state = assistant.mapping_drafts().status(user, workspace_id, layer)
    return MappingDraftState(
        job=_out(state.job) if state.job is not None else None,
        blocked=state.blocked,  # type: ignore[arg-type]
    )


@router.post("/{layer}", operation_id="startMappingDraft", status_code=202)
def start_mapping_draft(
    workspace_id: uuid.UUID,
    layer: ModelLayer,
    user: CurrentUser,
    assistant: AssistantServiceDep,
    body: StartMappingDraft | None = None,
) -> MappingDraftJob:
    """Draft the Layer's mappings with the AI (or only `tables`), as a background job (owners
    and editors): its suggestions replace the Layer's waiting ones (a table run: only those
    tables') in Mappings > Suggested; nothing changes. 409 `mapping_draft_unavailable` (not
    set up, no agent model, or no table in the Layer); 409 `mapping_draft_running` while the
    Layer runs already."""
    tables = body.tables if body is not None else None
    return _out(assistant.mapping_drafts().start(user, workspace_id, layer, tables or None))
