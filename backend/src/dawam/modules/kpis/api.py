"""``/api/v1/workspaces/{workspace_id}/kpis``: a Workspace's KPI catalog.

Handlers only translate HTTP to ``KpiService`` calls; the service authorizes every call
through the workspaces module's policy, so no handler looks at roles.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from dawam.modules.auth import CurrentUser
from dawam.modules.sources import SourceSystemService
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.pagination import DEFAULT_PAGE_SIZE, PageCursor, PageLimit

from .service import Kpi as KpiView
from .service import KpiService, KpiTarget, RejectedRuleSuggestion
from .suggestions import RuleSuggestion
from .tables import (
    AGGREGATION_MAX_LENGTH,
    MAX_LINKS,
    MAX_TARGETS,
    NAME_MAX_LENGTH,
    NOT_COMPUTABLE_NOTE_MAX_LENGTH,
    OWNER_MAX_LENGTH,
    REFRESH_MAX_LENGTH,
    SQL_MAX_LENGTH,
    TARGET_TEXT_MAX_LENGTH,
    TEXT_MAX_LENGTH,
    UNIT_MAX_LENGTH,
)

router = APIRouter(prefix="/workspaces/{workspace_id}/kpis", tags=["kpis"])


def kpi_service(request: Request) -> KpiService:
    state = request.app.state
    clock = state.services.clock
    workspaces = WorkspaceService(state.engine, clock=clock)
    return KpiService(
        state.engine,
        workspaces=workspaces,
        systems=SourceSystemService(state.engine, workspaces=workspaces, clock=clock),
        clock=clock,
    )


KpiServiceDep = Annotated[KpiService, Depends(kpi_service)]

KpiOrigin = Literal["user", "ai", "rule"]
KpiReviewState = Literal["live", "suggested", "accepted", "rejected"]
KpiDecision = Literal["added", "accepted", "rejected", "removed"]
Feasibility = Literal["computable", "needs_mapping", "needs_data"]
NotComputableReason = Literal["needs_redesign", "not_in_sources"]


def _text(max_length: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, max_length=max_length)]


Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX_LENGTH)
]
# Looser than the table's limits: the service answers `invalid_kpi`, naming the field.
LongText = _text(TEXT_MAX_LENGTH * 2)
UnitText = _text(UNIT_MAX_LENGTH * 2)
AggregationText = _text(AGGREGATION_MAX_LENGTH * 2)
OwnerText = _text(OWNER_MAX_LENGTH * 2)
RefreshText = _text(REFRESH_MAX_LENGTH * 2)
FormulaSql = Annotated[str, Field(max_length=SQL_MAX_LENGTH * 2)]


class Target(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    label: Annotated[str, Field(min_length=1, max_length=TARGET_TEXT_MAX_LENGTH * 2)] = Field(
        description="What the target is for, e.g. `FY2027`."
    )
    value: Annotated[str, Field(min_length=1, max_length=TARGET_TEXT_MAX_LENGTH * 2)] = Field(
        description="The target value, e.g. `95%`."
    )


class Kpi(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    source_system_id: uuid.UUID | None = Field(
        description="The Source System the KPI is documented under; null: the Data Warehouse."
    )
    name: str
    definition: str = Field(description="The business definition.")
    formula_text: str = Field(description="The formula in words.")
    formula_sql: str | None = Field(
        description="The formula as SQL against the DW Schema; null until it is written."
    )
    unit: str
    aggregation: str
    owner: str
    refresh_frequency: str
    targets: list[Target]
    origin: KpiOrigin
    rationale: str | None = Field(
        description="Why the AI suggested the KPI; null unless `origin` is `ai`."
    )
    based_on: list[str] = Field(
        description="What an AI suggestion is based on: the columns its formula reads, each "
        "checked to exist and hold data. Under a Source System its columns "
        "(`schema.table.column`); under the Data Warehouse columns of two or more Source "
        "Systems (`SYSTEM.schema.table.column`) or of the DW model (`core.table.column`, "
        "`mart.table.column`). Suggestions made before #703 list tables. Empty for other KPIs."
    )
    review_state: KpiReviewState = Field(
        description="`live`: added by hand or by a rule; `suggested`: an AI suggestion "
        "waiting for a decision; `accepted`: a suggestion someone accepted; `rejected`: one "
        "someone rejected or, accepted, later deleted. Only `live` and `accepted` KPIs (the "
        "KPIs tab) count elsewhere."
    )
    decision: KpiDecision | None = Field(
        description="`added` for a live KPI, else how the suggestion was decided; null "
        "while suggested."
    )
    decided_by: uuid.UUID | None = Field(
        description="Who added the KPI or decided on the suggestion; null if unknown."
    )
    decided_at: datetime | None
    not_computable: bool = Field(
        description="Someone marked the KPI as one the model can't compute yet (it then has "
        "no links)."
    )
    not_computable_note: str | None = Field(
        description="What is missing, when marked; null without a note."
    )
    not_computable_reason: NotComputableReason | None = Field(
        description="Why, when marked: `needs_redesign` (the data is in Staging but Core or "
        "Mart doesn't model it) or `not_in_sources` (no Source System has it)."
    )
    not_computable_tables: list[str] = Field(
        description="The Staging tables that hold the data, with `needs_redesign`."
    )
    link_status: Literal["supported", "needs_redesign", "not_in_sources", "not_linked"] = Field(
        description="`needs_redesign` or `not_in_sources`: marked as one the model can't "
        "compute yet, for that reason; `supported`: links at least one measure; "
        "`not_linked`: neither."
    )
    link_count: int = Field(description="How many DW columns the KPI links to.")
    feasibility: Feasibility | None = Field(
        description="Whether it can be computed from the Data Warehouse now; null when the "
        "KPI has no links (not checked yet)."
    )
    version: int = Field(description="Send it back when editing; a stale one gets 409.")
    created_at: datetime
    updated_at: datetime


SuggestionKind = Literal["sum", "avg", "count_distinct", "ratio", "mom_growth", "yoy_growth"]


class KpiSuggestion(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str = Field(
        description="Stable across renames and a measure moving from Core to Mart; send it to "
        "accept or dismiss the suggestion."
    )
    kind: SuggestionKind
    name: str
    definition: str
    formula_text: str
    formula_sql: str = Field(description="Written against the DW Schema.")
    aggregation: str
    layer: Literal["core", "mart"] = Field(description="The Layer of the fact it reads.")
    table_name: str
    column_ids: list[uuid.UUID] = Field(description="The DW columns the KPI will link to.")
    column_labels: list[str] = Field(description="Those columns as `layer.table.column`.")
    feasibility: Feasibility


class RejectedKpiSuggestion(KpiSuggestion):
    decided_by: uuid.UUID | None = Field(description="Who rejected it; null if unknown.")
    decided_at: datetime


class KpiSuggestions(BaseModel):
    items: list[KpiSuggestion]


class KpiPage(BaseModel):
    items: list[Kpi]
    next_cursor: str | None = Field(description="The `cursor` of the next page; null on the last.")
    rule_suggestions: list[KpiSuggestion] = Field(
        default=[],
        description="The open rule-based suggestions; only on the first page, and only when "
        "`rule_suggestions` is asked for.",
    )
    rejected_rule_suggestions: list[RejectedKpiSuggestion] = Field(
        default=[], description="The rejected rule-based suggestions, likewise."
    )


class CreateKpiRequest(BaseModel):
    name: Name
    source_system_id: uuid.UUID | None = Field(
        default=None,
        description="Document the KPI under this Source System; null: under the Data "
        "Warehouse (no setup needed).",
    )
    definition: LongText = ""
    formula_text: LongText = ""
    formula_sql: FormulaSql | None = None
    unit: UnitText = ""
    aggregation: AggregationText = ""
    owner: OwnerText = ""
    refresh_frequency: RefreshText = ""
    targets: list[Target] = Field(default=[], max_length=MAX_TARGETS * 2)


class UpdateKpiRequest(BaseModel):
    version: int = Field(description="The `version` you last saw.")
    name: Name | None = None
    definition: LongText | None = None
    formula_text: LongText | None = None
    formula_sql: FormulaSql | None = Field(
        default=None, description="Send null to clear it; leave it out to keep it."
    )
    unit: UnitText | None = None
    aggregation: AggregationText | None = None
    owner: OwnerText | None = None
    refresh_frequency: RefreshText | None = None
    targets: list[Target] | None = Field(default=None, max_length=MAX_TARGETS * 2)


def _out(kpi: KpiView) -> Kpi:
    return Kpi.model_validate(kpi)


def _targets(targets: list[Target]) -> list[KpiTarget]:
    return [KpiTarget(label=t.label, value=t.value) for t in targets]


def _rejected(rejected: RejectedRuleSuggestion) -> RejectedKpiSuggestion:
    return RejectedKpiSuggestion(
        **KpiSuggestion.model_validate(rejected.suggestion).model_dump(),
        decided_by=rejected.decided_by,
        decided_at=rejected.decided_at,
    )


@router.get("", operation_id="listKpis")
def list_kpis(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    kpis: KpiServiceDep,
    source_system_id: Annotated[
        uuid.UUID | None, Query(description="Only this Source System's KPIs.")
    ] = None,
    data_warehouse: Annotated[
        bool, Query(description="Only the Data Warehouse's KPIs (those under no Source System).")
    ] = False,
    review: Annotated[
        Literal["catalog", "all"],
        Query(
            description="`catalog`: the KPIs tab (live and accepted KPIs); `all`: suggested "
            "and rejected ones too (owners and editors)."
        ),
    ] = "catalog",
    rule_suggestions: Annotated[
        bool,
        Query(
            description="With `review=all`: add the open and the rejected rule-based "
            "suggestions to the first page (the Data Warehouse page)."
        ),
    ] = False,
    limit: PageLimit = DEFAULT_PAGE_SIZE,
    cursor: PageCursor = None,
) -> KpiPage:
    """The Workspace's KPIs, ordered by name. Without a filter, all of them. Any member
    reads the KPIs tab; `review=all` (owners and editors) adds the suggested and rejected
    KPIs. 404 for a Source System that is not in the Workspace; 422 `invalid_filter` if
    both scopes are given."""
    page = kpis.list(
        user,
        workspace_id,
        source_system_id=source_system_id,
        data_warehouse=data_warehouse,
        review=review,
        rule_suggestions=rule_suggestions,
        limit=limit,
        cursor=cursor,
    )
    return KpiPage(
        items=[_out(k) for k in page.items],
        next_cursor=page.next_cursor,
        rule_suggestions=[_suggestion(s) for s in page.rule_suggestions],
        rejected_rule_suggestions=[_rejected(r) for r in page.rejected_rule_suggestions],
    )


@router.post("", operation_id="createKpi", status_code=201)
def create_kpi(
    workspace_id: uuid.UUID, body: CreateKpiRequest, user: CurrentUser, kpis: KpiServiceDep
) -> Kpi:
    """Document a KPI as a draft (owners and editors), under a Source System or, with
    `source_system_id` null, under the Data Warehouse (which need not be set up). 404 for
    a Source System that is not in the Workspace; 422 `invalid_kpi`."""
    return _out(
        kpis.create(
            user,
            workspace_id,
            name=body.name,
            source_system_id=body.source_system_id,
            definition=body.definition,
            formula_text=body.formula_text,
            formula_sql=body.formula_sql,
            unit=body.unit,
            aggregation=body.aggregation,
            owner=body.owner,
            refresh_frequency=body.refresh_frequency,
            targets=_targets(body.targets),
        )
    )


class SuggestionKeyRequest(BaseModel):
    key: str = Field(min_length=1, max_length=200)


def _suggestion(suggestion: RuleSuggestion) -> KpiSuggestion:
    return KpiSuggestion.model_validate(suggestion)


class KpiLink(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    dw_column_id: uuid.UUID
    table_id: uuid.UUID
    layer: Literal["core", "mart"]
    table_name: str
    column_name: str
    role: str


class KpiLinks(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int = Field(description="The KPI's version; send it back with the next edit.")
    items: list[KpiLink]
    not_computable: bool = Field(
        description="The KPI is marked as one the model can't compute yet; it then has no links."
    )
    not_computable_note: str | None = Field(
        description="What is missing, when marked; null without a note."
    )
    not_computable_reason: NotComputableReason | None = Field(
        description="Why, when marked; null when not marked."
    )
    not_computable_tables: list[str] = Field(
        description="The Staging tables that hold the data, with `needs_redesign`."
    )


class LinkableColumns(BaseModel):
    items: list[KpiLink]


@router.get("/linkable-columns", operation_id="listLinkableColumns")
def list_linkable_columns(
    workspace_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> LinkableColumns:
    """The Core and Mart columns a KPI can link to (any member): measures first, then the
    others, by Layer and table. Empty before the Data Warehouse exists."""
    return LinkableColumns(
        items=[KpiLink.model_validate(c) for c in kpis.linkable_columns(user, workspace_id)]
    )


class KpiCoverageItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kpi_id: uuid.UUID
    source_system_id: uuid.UUID | None = Field(description="Null: a cross-system KPI.")
    state: Literal[
        "supported", "needs_mapping", "needs_data", "needs_redesign", "not_in_sources", "not_linked"
    ] = Field(
        description="`supported`: linked to a measure and computable; `needs_mapping`; "
        "`needs_data`: linked but its columns are missing; `needs_redesign` or "
        "`not_in_sources`: marked as not computable yet, for that reason; `not_linked`."
    )


class KpiCoverage(BaseModel):
    items: list[KpiCoverageItem]


@router.get("/coverage", operation_id="getKpiCoverage")
def get_coverage(workspace_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep) -> KpiCoverage:
    """How far the model supports each KPI of the KPIs tab (any member), with its Source
    System, so a client can count by state and by Source System."""
    return KpiCoverage(
        items=[KpiCoverageItem.model_validate(c) for c in kpis.coverage(user, workspace_id)]
    )


@router.get("/suggestions", operation_id="listKpiSuggestions")
def list_suggestions(
    workspace_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> KpiSuggestions:
    """The rule-based KPI suggestions for the DW Schema (any member), by name: a computed
    list, not KPIs. Sums and averages of additive measures, distinct counts of dimension
    keys, ratios of measures, and month-over-month and year-over-year growth, with formula SQL.
    Measures that trace to the same Core measure are one suggestion; dismissed and accepted
    ones are left out. Empty before the Data Warehouse is set up."""
    return KpiSuggestions(items=[_suggestion(s) for s in kpis.rule_suggestions(user, workspace_id)])


@router.post("/suggestions/accept", operation_id="acceptKpiSuggestion", status_code=201)
def accept_suggestion(
    workspace_id: uuid.UUID, body: SuggestionKeyRequest, user: CurrentUser, kpis: KpiServiceDep
) -> Kpi:
    """Accept a suggestion, or a rejected one after all (owners and editors): it becomes a
    draft Data Warehouse KPI with `origin` `rule`, review state `accepted`, its formula SQL
    and links, and any dismissal is cleared. 404 if no such suggestion is open."""
    return _out(kpis.accept_suggestion(user, workspace_id, body.key))


@router.post(
    "/suggestions/dismiss",
    operation_id="dismissKpiSuggestion",
    status_code=204,
    response_class=Response,
)
def dismiss_suggestion(
    workspace_id: uuid.UUID, body: SuggestionKeyRequest, user: CurrentUser, kpis: KpiServiceDep
) -> Response:
    """Reject a suggestion (owners and editors): rule runs never propose it again and it is
    listed as rejected and the decision is audited. 404 if there is no such suggestion;
    409 `invalid_review_state` if it was accepted and its KPI is in the KPIs tab."""
    kpis.dismiss_suggestion(user, workspace_id, body.key)
    return Response(status_code=204)


class KpiFeasibility(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    feasibility: Feasibility = Field(
        description="`computable`: every input exists and is mapped; `needs_mapping`: they "
        "exist but some are unmapped; `needs_data`: some are missing from the DW Schema."
    )
    unmapped: list[str] = Field(description="`table.column` of the inputs no mapping fills.")


@router.get("/{kpi_id}", operation_id="getKpi")
def get_kpi(
    workspace_id: uuid.UUID, kpi_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> Kpi:
    """Open a KPI (any member; a suggested or rejected one only owners and editors)."""
    return _out(kpis.get(user, workspace_id, kpi_id))


@router.post("/{kpi_id}/accept", operation_id="acceptKpi")
def accept_kpi(
    workspace_id: uuid.UUID, kpi_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> Kpi:
    """Accept an AI-suggested KPI, or a rejected one after all (owners and editors): it
    joins the KPIs tab as `accepted`. 409 `invalid_review_state` otherwise."""
    return _out(kpis.accept(user, workspace_id, kpi_id))


@router.post("/{kpi_id}/reject", operation_id="rejectKpi")
def reject_kpi(
    workspace_id: uuid.UUID, kpi_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> Kpi:
    """Reject an AI-suggested KPI (owners and editors): it moves to `rejected`. 409
    `invalid_review_state` unless it is suggested."""
    return _out(kpis.reject(user, workspace_id, kpi_id))


@router.patch("/{kpi_id}", operation_id="updateKpi")
def update_kpi(
    workspace_id: uuid.UUID,
    kpi_id: uuid.UUID,
    body: UpdateKpiRequest,
    user: CurrentUser,
    kpis: KpiServiceDep,
) -> Kpi:
    """Edit a KPI (owners and editors); fields left out stay as they are. 409 `version_conflict`
    if `version` is stale, 409 `invalid_review_state` for a suggested or rejected KPI (accept it
    first); 422 `invalid_kpi`."""
    changes = body.model_dump(exclude_unset=True, exclude={"version"})
    if "targets" in changes and body.targets is not None:
        changes["targets"] = _targets(body.targets)
    # Null means "leave as is" for every field but the formula SQL, which it clears.
    changes = {k: v for k, v in changes.items() if v is not None or k == "formula_sql"}
    return _out(kpis.update(user, workspace_id, kpi_id, version=body.version, changes=changes))


class SetKpiLinksRequest(BaseModel):
    version: int = Field(description="The KPI's `version` you last saw.")
    dw_column_ids: list[uuid.UUID] = Field(
        max_length=MAX_LINKS * 2,
        description="Every DW column the KPI uses (replaces the current links): Core or Mart "
        "columns: Mart when it holds the measure and the KPI's breakdowns, otherwise Core. "
        "Empty with `not_computable`.",
    )
    not_computable: bool = Field(
        default=False,
        description="Mark the KPI as one the model can't compute yet; this clears its links, "
        "and saving links clears the mark. Not with `dw_column_ids` (422).",
    )
    not_computable_note: str | None = Field(
        default=None,
        max_length=NOT_COMPUTABLE_NOTE_MAX_LENGTH,
        description="What is missing for the model to compute the KPI; may be empty.",
    )
    not_computable_reason: NotComputableReason | None = Field(
        default=None,
        description="Why the model can't compute it: `needs_redesign` (the data is in a Source "
        "System; Core or Mart needs a redesign) or `not_in_sources`. Required with "
        "`not_computable` (422).",
    )
    formula_sql: FormulaSql | None = Field(
        default=None,
        description="The KPI's Formula SQL, saved with the links in one transaction (null or "
        "empty clears it); leave out to keep it as it is. Checked as `PATCH` checks it.",
    )


@router.get("/{kpi_id}/links", operation_id="getKpiLinks")
def get_links(
    workspace_id: uuid.UUID, kpi_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> KpiLinks:
    """The DW columns a KPI uses (any member), by Layer, table and position."""
    return KpiLinks.model_validate(kpis.links(user, workspace_id, kpi_id))


@router.put("/{kpi_id}/links", operation_id="setKpiLinks")
def set_links(
    workspace_id: uuid.UUID,
    kpi_id: uuid.UUID,
    body: SetKpiLinksRequest,
    user: CurrentUser,
    kpis: KpiServiceDep,
) -> KpiLinks:
    """Replace the DW columns a KPI uses (owners and editors); each becomes a `kpi` lineage
    edge. 404 `not_set_up`
    without a Data Warehouse; 409 `version_conflict` if `version` is stale, 409
    `invalid_review_state` for a suggested or rejected KPI; 422
    `invalid_kpi_link` (also a mark together with columns)."""
    return KpiLinks.model_validate(
        kpis.set_links(
            user,
            workspace_id,
            kpi_id,
            version=body.version,
            dw_column_ids=body.dw_column_ids,
            not_computable=body.not_computable,
            not_computable_note=body.not_computable_note,
            not_computable_reason=body.not_computable_reason,
            formula_sql=body.formula_sql if "formula_sql" in body.model_fields_set else ...,
        )
    )


@router.get("/{kpi_id}/feasibility", operation_id="getKpiFeasibility")
def get_feasibility(
    workspace_id: uuid.UUID, kpi_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> KpiFeasibility:
    """Whether the KPI (a rule or an AI suggestion, or any other) can be computed from the
    DW Schema (any member): `computable`, `needs_mapping` or `needs_data`."""
    return KpiFeasibility.model_validate(kpis.feasibility(user, workspace_id, kpi_id))


@router.delete("/{kpi_id}", operation_id="deleteKpi", status_code=204, response_class=Response)
def delete_kpi(
    workspace_id: uuid.UUID, kpi_id: uuid.UUID, user: CurrentUser, kpis: KpiServiceDep
) -> Response:
    """Delete a KPI (owners and editors). One added by hand is deleted; one that came from
    an AI suggestion moves to `rejected` instead (an accepted one as removed)."""
    kpis.delete(user, workspace_id, kpi_id)
    return Response(status_code=204)
