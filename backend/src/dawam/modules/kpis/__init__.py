"""KPIs module: the KPI catalog (spec §6.13, stories 73, 74).

Public interface. Other modules import only what is re-exported here:

- ``KpiService``: document, list, open, edit and delete a Workspace's KPIs (``Kpi``,
  ``KpiPage``, ``KpiTarget``), under a Source System or under the Data Warehouse
  (``source_system_id`` ``None``; no Data Warehouse setup needed). Every call
  authorizes through the workspaces module's policy; every change is audited and
  recorded as activity. A KPI has a review state: ``live`` (added
  by hand or by a rule), ``suggested``, ``accepted`` or ``rejected``; only live and
  accepted KPIs (the KPIs tab) are listed by default and count in DW generation, links,
  lineage, the score, exports and the assistant's reads. ``suggest`` creates the AI's
  suggestions as ``suggested`` KPIs (``origin`` ``ai``, with a ``rationale``),
  create-only: it skips names of the same scope in any review state, redacts values the
  PII validators match, and audits each KPI as ``via=ai``. Under the Data Warehouse a
  suggestion must be cross-system (based on tables of two or more Source Systems, or on DW
  model tables) and, once the DW model exists, keeps formula SQL that fits it, linked to the
  columns it reads; ``cross_system_readiness`` (``CrossSystemReadiness``) tells whether a
  Workspace may have cross-system KPIs suggested. ``accept`` / ``reject`` decide
  on them; ``delete`` moves a KPI that came from a suggestion to rejected ("removed").
  Formula SQL is one SELECT query validated with sqlglot against the Core and Mart tables of
  the Data Warehouse (only parsed before it is set up). ``links`` / ``set_links`` read and
  replace the DW columns a KPI uses (``KpiLinks``, ``KpiLink``), Core or Mart columns,
  stored with ``kpi`` lineage edges.
  ``link_candidates`` (``LinkCandidates``) lists the KPIs with no links or no formula SQL and
  the DW Schema, for the AI to propose them.
- ``rule_suggestions`` / ``accept_suggestion`` / ``dismiss_suggestion`` (``RuleSuggestion``):
  the rule-based KPI suggestions (spec §6.13, story 77): a computed list from the DW Schema
  (sum and average of additive measures, distinct count of dimension keys, ratios, month-over-
  month and year-over-year growth; one per Core measure through lineage), each with formula SQL
  and a feasibility. Accepting one creates a draft KPI (``origin`` ``rule``) with its links;
  a dismissed one stays hidden. ``feasibility`` (``KpiFeasibility``) tells for any KPI,
  an AI suggestion included, whether it is *computable*, *needs mapping* or *needs data*.
- ``kpi_names`` (in the caller's session, no permission check): the names of the given
  KPIs of a Workspace in the KPIs tab, for the lineage graph's ``kpi`` nodes.
- ``kpis_for_score`` (in the caller's session, no permission check): the Workspace's KPIs as
  the warehouse score's DW-wide KPI checks read them (``ScoreService(kpis=...)``); a change
  to a KPI or its links asks for a rescore.
- ``KpiLinkHandler``: the Change Set handler for ``kpi`` objects (``formula_sql`` and
  ``links``); the composition root registers it.
- ``plan_kpi_propagation`` (in the caller's session, no permission check): the KPI items of a
  propagation (``KpiPlan``): formula SQL respelled after a rename, links and formula
  re-pointed from Core to the Mart column now mapped from it, and the KPIs a removal breaks.
  ``KpiPropagationHandler`` is the handler for its ``kpi_formula`` items.
- For the ``deletions`` module (in the caller's session, no permission check):
  ``system_kpis`` / ``release_system_kpis`` (``SystemKpis``, ``KpiRef``) read and apply what a
  Source System's permanent delete does to its KPIs (linked ones re-homed to the Data
  Warehouse, the rest deleted), and ``kpis_linked_to`` names the KPIs linked to DW columns.
- ``plan_kpi_transpile`` (in the caller's session, no permission check): the ``kpi_formula``
  items (and "manual" flags) that move KPI formulas to a new target platform's dialect, for
  the warehouse's platform change; ``kpi_formulas_check`` fills the warehouse's port that
  refuses a direct platform edit while a KPI holds formula SQL.
- ``router``: ``GET|POST /workspaces/{workspace_id}/kpis``,
  ``GET|PATCH|DELETE /workspaces/{workspace_id}/kpis/{kpi_id}``,
  ``POST /workspaces/{workspace_id}/kpis/{kpi_id}/accept|reject``,
  ``GET|PUT /workspaces/{workspace_id}/kpis/{kpi_id}/links``,
  ``GET /workspaces/{workspace_id}/kpis/{kpi_id}/feasibility``,
  ``GET /workspaces/{workspace_id}/kpis/suggestions`` and ``POST .../suggestions/accept|dismiss``.

- ``KpiLinkSuggestionService`` (``AutoLinkAnswer``, ``AutoLinkTargets``): the Auto-link job's
  suggestions (spec §6.13): ``targets`` lists the KPIs a job reads, ``store`` validates and
  keeps its answers (columns checked like a save, or what the model lacks to compute the KPI),
  one waiting suggestion per KPI; ``waiting``, ``accept`` (the same save as ``set_links``),
  ``accept_all`` and ``reject`` decide them. One is stale once the DW Schema changed
  (``schema_version``) and can only be rejected. Routes: ``GET
  /workspaces/{workspace_id}/kpi-link-suggestions``, ``POST .../accept-all``,
  ``POST .../{kpi_id}/accept`` and ``DELETE .../{kpi_id}``.

Owns the ``kpis``, ``kpi_links``, ``kpi_link_suggestions`` and ``kpi_suggestion_dismissals``
tables.
"""

from fastapi import APIRouter

from .api import router as kpis_router
from .deletion import KpiRef, SystemKpis, kpis_linked_to, release_system_kpis, system_kpis
from .link_changes import KpiLinkHandler
from .link_suggestion_api import router as link_suggestion_router
from .link_suggestions import (
    DROPS_MEASURES,
    NO_SQL,
    SCOPES,
    AutoLinkAnswer,
    AutoLinkTargets,
    KpiLinkSuggestionService,
    StoredSuggestions,
    schema_version,
)
from .links import kpi_names
from .platform_change import kpi_formulas_check, plan_kpi_transpile
from .propagation import KpiPlan, KpiPropagationHandler, plan_kpi_propagation
from .score_feed import kpis_for_score
from .service import (
    CrossSystemReadiness,
    Kpi,
    KpiFeasibility,
    KpiLink,
    KpiLinks,
    KpiPage,
    KpiService,
    KpiSuggestion,
    KpiTarget,
    LinkCandidates,
    SuggestedKpis,
)
from .suggestions import RuleSuggestion

router = APIRouter()
router.include_router(kpis_router)
router.include_router(link_suggestion_router)

__all__ = [
    "DROPS_MEASURES",
    "NO_SQL",
    "SCOPES",
    "AutoLinkAnswer",
    "AutoLinkTargets",
    "CrossSystemReadiness",
    "Kpi",
    "KpiFeasibility",
    "KpiLink",
    "KpiLinkHandler",
    "KpiLinkSuggestionService",
    "KpiLinks",
    "KpiPage",
    "KpiPlan",
    "KpiPropagationHandler",
    "KpiRef",
    "KpiService",
    "KpiSuggestion",
    "KpiTarget",
    "LinkCandidates",
    "RuleSuggestion",
    "StoredSuggestions",
    "SuggestedKpis",
    "SystemKpis",
    "kpi_formulas_check",
    "kpi_names",
    "kpis_for_score",
    "kpis_linked_to",
    "plan_kpi_propagation",
    "plan_kpi_transpile",
    "release_system_kpis",
    "router",
    "schema_version",
    "system_kpis",
]
