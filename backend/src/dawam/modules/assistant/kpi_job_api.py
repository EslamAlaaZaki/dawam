"""``.../systems/{system_id}/kpi-suggestions``: AI KPI suggestions for one Source System, and
``.../data-warehouse/kpi-suggestions``: cross-system ones for the Data Warehouse, as a
background job (spec §6.13, story 75).

Handlers only translate HTTP to ``KpiSuggestionJobs`` calls; the service authorizes every
call through the workspaces module's policy.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, model_validator

from dawam.modules.auth import CurrentUser
from dawam.modules.jobs import Job

from .api import AssistantServiceDep

router = APIRouter(
    prefix="/workspaces/{workspace_id}/systems/{system_id}/kpi-suggestions", tags=["kpis"]
)
dw_router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse/kpi-suggestions", tags=["kpis"]
)
auto_link_router = APIRouter(prefix="/workspaces/{workspace_id}/kpi-auto-link", tags=["kpis"])


class KpiSuggestionJob(BaseModel):
    job_id: uuid.UUID
    status: Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]
    error: str | None = Field(description="Why the job failed; null otherwise.")
    created: int | None = Field(
        description="New suggested KPIs; null until the job has succeeded. Zero is a normal "
        "outcome: nothing differs from the KPIs already there."
    )
    dropped: int | None = Field(
        description="Suggestions the data can't compute, still dropped after the fix rounds: "
        "they named a column that is not there or holds no data or, for the Data Warehouse, "
        "one Source System's columns only (the job log gives each reason); null until the "
        "job has succeeded."
    )
    skipped: int | None = Field(
        description="Suggestions skipped because a KPI of that name exists there (any review "
        "state); null until the job has succeeded."
    )
    without_sql: int | None = Field(
        default=None,
        description="Data Warehouse suggestions created in words only, their formula SQL not "
        "fitting the DW Schema; 0 for a Source System; null until the job has succeeded "
        "(and for jobs before #703).",
    )
    created_at: datetime
    finished_at: datetime | None


class LatestKpiSuggestionJob(BaseModel):
    job: KpiSuggestionJob | None = Field(description="The newest job; null if none ran yet.")


class LatestDwKpiSuggestionJob(BaseModel):
    job: KpiSuggestionJob | None = Field(description="The newest job; null if none ran yet.")
    available: bool = Field(
        description="Whether a job may start: the Workspace has at least two Source Systems "
        "or a DW model."
    )
    source_systems: int = Field(description="The Workspace's Source Systems, deleted ones not.")
    dw_model: bool = Field(description="Whether the DW model exists (Core or Mart has tables).")


def _out(job: Job) -> KpiSuggestionJob:
    result = job.result or {}

    def count(key: str) -> int | None:
        value = result.get(key)
        return value if isinstance(value, int) and job.status == "succeeded" else None

    return KpiSuggestionJob(
        job_id=job.id,
        status=job.status,  # type: ignore[arg-type]  # the jobs table's CHECK values
        error=job.error,
        created=count("created"),
        dropped=count("dropped"),
        skipped=count("skipped"),
        without_sql=count("without_sql"),
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


@router.post("", operation_id="startKpiSuggestions", status_code=202)
def start_kpi_suggestions(
    workspace_id: uuid.UUID,
    system_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> KpiSuggestionJob:
    """Suggest KPIs for this Source System with the AI, as a background job (owners and
    editors). The AI reads this system only and sees every KPI under it in every review
    state; suggestions land in the Suggested tab. 409 `kpi_suggestions_running` while a job
    runs for this system already."""
    return _out(assistant.kpi_suggestions().start(user, workspace_id, system_id))


@router.get("", operation_id="getKpiSuggestions")
def get_kpi_suggestions(
    workspace_id: uuid.UUID,
    system_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> LatestKpiSuggestionJob:
    """The newest KPI suggestion job of this Source System, with its outcome once it has
    succeeded (owners and editors)."""
    job = assistant.kpi_suggestions().latest(user, workspace_id, system_id)
    return LatestKpiSuggestionJob(job=_out(job) if job is not None else None)


@dw_router.post("", operation_id="startDwKpiSuggestions", status_code=202)
def start_dw_kpi_suggestions(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> KpiSuggestionJob:
    """Suggest cross-system KPIs for the Data Warehouse with the AI, as a background job
    (owners and editors): only KPIs that need two or more Source Systems or the DW model. The
    AI sees every KPI in the Workspace in every review state; suggestions land in the Data
    Warehouse's Suggested tab. 409 `kpi_suggestions_unavailable` until the Workspace has two
    Source Systems or a DW model; 409 `kpi_suggestions_running` while a job runs already."""
    return _out(assistant.kpi_suggestions().start_dw(user, workspace_id))


@dw_router.get("", operation_id="getDwKpiSuggestions")
def get_dw_kpi_suggestions(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> LatestDwKpiSuggestionJob:
    """The newest cross-system KPI suggestion job, with its outcome once it has succeeded,
    and whether one may start (owners and editors)."""
    job, readiness = assistant.kpi_suggestions().latest_dw(user, workspace_id)
    return LatestDwKpiSuggestionJob(
        job=_out(job) if job is not None else None,
        available=readiness.ready,
        source_systems=readiness.source_systems,
        dw_model=readiness.dw_model,
    )


class StartAutoLinkRequest(BaseModel):
    scope: Literal["all", "unlinked", "without_sql"] | None = Field(
        default=None,
        description="`all`: every live or accepted KPI; `unlinked`: those with no links and no "
        "can't-compute mark; `without_sql`: linked ones with no Formula SQL. Leave out with "
        "`kpi_id`.",
    )
    kpi_id: uuid.UUID | None = Field(
        default=None, description="Auto-link this one live or accepted KPI instead."
    )

    @model_validator(mode="after")
    def _one(self) -> StartAutoLinkRequest:
        if (self.scope is None) == (self.kpi_id is None):
            raise ValueError("Send either a scope or a kpi_id.")
        return self


class AutoLinkJob(BaseModel):
    job_id: uuid.UUID
    status: Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]
    error: str | None = Field(description="Why the job failed; null otherwise.")
    scope: Literal["all", "unlinked", "without_sql", "kpi"]
    kpi_id: uuid.UUID | None = Field(description="The KPI of a one-KPI job (`kpi`); null else.")
    linked: int | None = Field(
        description="KPIs with links suggested; null until the job has succeeded."
    )
    cannot_compute: int | None = Field(
        description="KPIs the model can't compute, suggested as such; null until it succeeded."
    )
    skipped: int | None = Field(
        description="Answers skipped, each with its reason in the Skipped list (source "
        "`auto_link`); null until the job has succeeded."
    )
    unchanged: int | None = Field(
        default=None,
        description="KPIs whose answer changes nothing (their links, Formula SQL or mark "
        "stay), so nothing was suggested; null until the job has succeeded.",
    )
    created_at: datetime
    finished_at: datetime | None


class LatestAutoLinkJob(BaseModel):
    job: AutoLinkJob | None = Field(description="The newest job; null if none ran yet.")


def _auto_link_out(job: Job) -> AutoLinkJob:
    result = job.result or {}
    params = job.params or {}

    def count(key: str) -> int | None:
        value = result.get(key)
        return value if isinstance(value, int) and job.status == "succeeded" else None

    return AutoLinkJob(
        job_id=job.id,
        status=job.status,  # type: ignore[arg-type]  # the jobs table's CHECK values
        error=job.error,
        scope="kpi" if params.get("kpi_id") else params.get("scope") or "all",
        kpi_id=uuid.UUID(params["kpi_id"]) if params.get("kpi_id") else None,
        linked=count("linked"),
        cannot_compute=count("cannot_compute"),
        skipped=count("skipped") if "skipped" in result else count("dropped"),  # older jobs
        unchanged=count("unchanged"),
        created_at=job.created_at,
        finished_at=job.finished_at,
    )


@auto_link_router.post("", operation_id="startKpiAutoLink", status_code=202)
def start_kpi_auto_link(
    workspace_id: uuid.UUID,
    body: StartAutoLinkRequest,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> AutoLinkJob:
    """Start Auto-link with the AI, as a background job (owners and editors), for a `scope`
    or one `kpi_id`: it suggests the DW columns each KPI links to with its Formula SQL, or
    what the model lacks to compute it; suggestions
    wait in the Link suggestions tab and nothing changes until accepted. 409
    `kpi_auto_link_unavailable` before Core or Mart has tables (or without an agent model);
    409 `kpi_auto_link_running` while a job runs for the Workspace."""
    return _auto_link_out(
        assistant.kpi_auto_link().start(user, workspace_id, body.kpi_id, body.scope or "all")
    )


@auto_link_router.get("", operation_id="getKpiAutoLink")
def get_kpi_auto_link(
    workspace_id: uuid.UUID, user: CurrentUser, assistant: AssistantServiceDep
) -> LatestAutoLinkJob:
    """The newest Auto-link job of the Workspace, with its counts once it has succeeded
    (owners and editors)."""
    job = assistant.kpi_auto_link().latest(user, workspace_id)
    return LatestAutoLinkJob(job=_auto_link_out(job) if job is not None else None)
