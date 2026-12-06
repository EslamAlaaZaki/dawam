"""``/api/v1/workspaces/{workspace_id}/kpi-link-suggestions``: what the Auto-link job suggests
for KPIs, waiting for a decision (spec §6.13).

Handlers only translate HTTP to ``KpiLinkSuggestionService`` calls; the service authorizes
every call through the workspaces module's policy.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.clock import Clock

from .api import KpiLink, KpiServiceDep
from .link_suggestions import KpiLinkSuggestionService
from .link_suggestions import LinkSuggestion as LinkSuggestionView

router = APIRouter(prefix="/workspaces/{workspace_id}/kpi-link-suggestions", tags=["kpis"])


def link_suggestion_service(request: Request, kpis: KpiServiceDep) -> KpiLinkSuggestionService:
    state = request.app.state
    clock: Clock = state.services.clock
    return KpiLinkSuggestionService(
        state.engine,
        workspaces=WorkspaceService(state.engine, clock=clock),
        kpis=kpis,
        clock=clock,
    )


SuggestionsDep = Annotated[KpiLinkSuggestionService, Depends(link_suggestion_service)]


class LinkSuggestion(BaseModel):
    kpi_id: uuid.UUID
    kpi_name: str
    source_system_id: uuid.UUID | None = Field(description="Null: a Data Warehouse KPI.")
    version: int = Field(description="The KPI's version; send it back to accept.")
    columns: list[KpiLink] = Field(description="The columns to link; empty with a note.")
    cannot_compute_note: str | None = Field(
        description="What the model lacks to compute the KPI; null when columns are suggested."
    )
    cannot_compute_reason: Literal["needs_redesign", "not_in_sources"] | None = Field(
        description="Why the model can't compute it: the data is in Staging but Core or Mart "
        "doesn't model it, or no Source System has it; null when columns are suggested."
    )
    staging_tables: list[str] = Field(
        description="The Staging tables that hold the data, with `needs_redesign`."
    )
    current_columns: list[KpiLink] = Field(
        description="The columns the KPI links to now; a suggestion for a linked KPI changes them."
    )
    formula_sql: str | None = Field(
        description="The Formula SQL to save with the links, checked against them; null keeps "
        "the KPI's own (none was suggested, it failed its checks, or it is the same)."
    )
    current_formula_sql: str | None = Field(description="The KPI's Formula SQL now.")
    sql_fix_needed: bool = Field(
        description="New links without SQL while the KPI's Formula SQL reads other columns: "
        "update the SQL after accepting (Edit). Accept all leaves it."
    )
    stale: bool = Field(description="It is out of date (`out_of_date`): it can only be rejected.")
    out_of_date: str | None = Field(
        description="Why it no longer applies (re-checked on read): its KPI left the KPIs tab, "
        "its Formula SQL changed since the run, or a column it links was deleted, renamed or "
        "no longer links. It can only be "
        "rejected, and accepting it is 409 `suggestion_stale`. Null while it applies."
    )
    created_at: datetime


class LinkSuggestions(BaseModel):
    items: list[LinkSuggestion]


class AcceptLinkSuggestionRequest(BaseModel):
    version: int = Field(description="The KPI's `version` you last saw.")


class AcceptedAllLinkSuggestions(BaseModel):
    accepted: int
    skipped: int = Field(description="Out of date ones and ones that no longer save; they stay.")
    needs_sql_fix: int = Field(
        description="Ones whose KPI's Formula SQL reads other columns (`sql_fix_needed`); they "
        "stay."
    )


def _out(s: LinkSuggestionView) -> LinkSuggestion:
    return LinkSuggestion(
        kpi_id=s.kpi_id,
        kpi_name=s.kpi_name,
        source_system_id=s.source_system_id,
        version=s.version,
        columns=[KpiLink.model_validate(c) for c in s.columns],
        cannot_compute_note=s.cannot_compute_note,
        cannot_compute_reason=s.cannot_compute_reason,
        staging_tables=s.staging_tables,
        current_columns=[KpiLink.model_validate(c) for c in s.current_columns],
        formula_sql=s.formula_sql,
        current_formula_sql=s.current_formula_sql,
        sql_fix_needed=s.sql_fix_needed,
        stale=s.out_of_date is not None,
        out_of_date=s.out_of_date,
        created_at=s.created_at,
    )


@router.get("", operation_id="listKpiLinkSuggestions")
def list_link_suggestions(
    workspace_id: uuid.UUID, user: CurrentUser, suggestions: SuggestionsDep
) -> LinkSuggestions:
    """The waiting Auto-link suggestions (owners and editors), by KPI name; out of date ones
    included, with the reason."""
    return LinkSuggestions(items=[_out(s) for s in suggestions.waiting(user, workspace_id)])


@router.post("/accept-all", operation_id="acceptAllKpiLinkSuggestions")
def accept_all_link_suggestions(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    suggestions: SuggestionsDep,
    source_system_id: Annotated[
        uuid.UUID | None, Query(description="Only the suggestions for this Source System's KPIs.")
    ] = None,
) -> AcceptedAllLinkSuggestions:
    """Accept every waiting suggestion that can be (owners and editors): each saves like
    `PUT .../links`. Out of date ones and ones that no longer save are skipped and stay, and
    so are ones that need an SQL fix (`needs_sql_fix`)."""
    done = suggestions.accept_all(user, workspace_id, source_system_id=source_system_id)
    return AcceptedAllLinkSuggestions(
        accepted=done.accepted, skipped=done.skipped, needs_sql_fix=done.needs_sql_fix
    )


@router.post(
    "/{kpi_id}/accept",
    operation_id="acceptKpiLinkSuggestion",
    status_code=204,
    response_class=Response,
)
def accept_link_suggestion(
    workspace_id: uuid.UUID,
    kpi_id: uuid.UUID,
    body: AcceptLinkSuggestionRequest,
    user: CurrentUser,
    suggestions: SuggestionsDep,
) -> Response:
    """Accept a suggestion (owners and editors): it saves the links with its Formula SQL in
    one transaction, or marks the KPI as not
    computable with the note, like `PUT .../links`, and is deleted. 404 without a suggestion;
    409 `suggestion_stale` when it is out of date; 409 `version_conflict` if
    `version` is stale."""
    suggestions.accept(user, workspace_id, kpi_id, version=body.version)
    return Response(status_code=204)


@router.delete(
    "/{kpi_id}",
    operation_id="rejectKpiLinkSuggestion",
    status_code=204,
    response_class=Response,
)
def reject_link_suggestion(
    workspace_id: uuid.UUID, kpi_id: uuid.UUID, user: CurrentUser, suggestions: SuggestionsDep
) -> Response:
    """Reject a suggestion (owners and editors); an out of date one too. 404 without one."""
    suggestions.reject(user, workspace_id, kpi_id)
    return Response(status_code=204)
