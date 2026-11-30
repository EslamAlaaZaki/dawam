"""Sources module: Source Systems and their System Codes (spec story 39).

Public interface. Other modules import only what is re-exported here:

- ``SourceSystemService``: create, list, open and edit a Workspace's Source Systems
  (``SourceSystem``, ``SourceSystemPage``). Every call authorizes through the
  workspaces module's policy; changing a System Code is owner-only.
- ``ConnectionService``: owners see, test and save a Source System's live database
  Connection (``Connection``); the password is sealed and never returned.
- ``SnapshotService``: owners and editors extract metadata from the Connection into a
  Snapshot (``start_extraction`` queues an ``extract`` job; ``run_extraction`` is its
  handler, which ``dawam.job_handlers`` registers); members read Snapshots (``list``,
  ``get``: ``SnapshotSummary``, ``SnapshotContent``) and browse and search the Source
  Schema (``source_schema``, ``search``: ``SourceSchema``, ``SearchHit``).
- ``SchemaImportService``: owners and editors download the Schema Import template, validate
  and upload a filled one (a Snapshot with ``origin = import``) and ask for a live
  Connection; members see which features an imported system lacks (``ImportResult``,
  ``ImportStatus``).
- ``EnhancementService``: owners and editors add descriptions, tags, a sensitivity flag,
  and (tables) a classification and SCD hint to Source Objects; each change is audited
  (``source_table`` / ``source_column`` entities) and appears in the activity feed.
- ``CatalogSuggestionService``: data catalog suggestions (spec §6.19). Owners and editors who
  may ask the assistant ``start`` a ``catalog_suggest`` job (``CATALOG_SUGGEST_JOB``, one per
  Source System at a time; ``run`` is its handler, which ``dawam.job_handlers`` registers with
  the agent model's ``RoleService``, the ``PiiDocumentSearch`` port and the member lookup).
  The AI (``catalog_ai``) fills only empty table descriptions, classifications and SCD hints
  (``master`` and ``reference`` tables) and column descriptions, from metadata plus, as the
  AI privacy settings allow, profile statistics, Documents and guarded ``DISTINCT`` source
  queries. Owners and editors list (``CatalogSuggestion``), accept (as written: audited
  ``via=ai`` and marked in ``ai_fields``; or edited: a person's value), reject and accept all;
  a new Snapshot expires pending suggestions of objects it lacks.
- ``SourceEnhancementHandler(object_type)``: the ``changesets`` engine's handler for
  ``source_table`` and ``source_column`` items (enhancement updates); the composition root
  registers one of each.
- ``PiiService``: the PII folder (``PiiColumn``, one row per column with every
  ``PiiFinding`` on it): any member reads the PII tab; owners and editors ``accept`` (sets
  ``is_sensitive`` and the PII category), ``reject`` or ``accept_rejected`` a column with
  all its findings, ``add`` a column as PII by hand and ``remove`` PII; decisions are
  audited. Name rules run on every new Snapshot. ``is_protected`` is the one Protected
  Column policy: ``is_sensitive`` or a ``suggested``/``accepted`` finding.
- ``DataDictionaryService``: any member exports the latest Snapshot with its enhancements as
  an XLSX data dictionary (``DataDictionary``, never values); ``files`` saves it to the file
  area. ``GET .../systems/{system_id}/data-dictionary`` downloads it.
- ``PiiScanService``: owners and editors Detect PII in selected tables of a Source System
  (``start_detection`` queues, independent of each other, a ``pii_scan`` value scan when the
  system has a live Connection and a ``pii_ai_detect`` AI detection; ``run_scan`` is the value
  scan's handler, which ``dawam.job_handlers`` registers). Sampled values are tested in memory
  against ``dawam.platform.pii_validators`` and discarded; only the match ratio is stored, as
  the evidence of a ``suggested`` finding (confidence at least 0.5).
- ``PiiAiDetectService``: ``run_detection`` is the ``pii_ai_detect`` handler. The
  Workspace's agent model reads the tables' metadata, existing findings and rule catalogue,
  never a data value, and may search the Documents through a ``PiiDocumentSearch`` the
  composition root fills; validated answers become ``ai`` findings.
- ``RelationshipService``: owners and editors infer undeclared relationships of a Source System
  (``start_inference`` queues an ``infer_relationships`` job; ``run_inference`` is its handler,
  which ``dawam.job_handlers`` registers with the agent model's ``RoleService``). The rules
  (name similarity and JOIN conditions parsed with sqlglot from view and routine text) and the
  AI (``relationship_ai``: metadata only) guess pairs side by side; their union is counted on
  the source with a live Connection (counts only, 45 s per query) and the counts set the
  confidence. Pairs at or above the threshold (default 0.6) are kept as ``suggested``
  ``Relationship`` rows with their evidence. Any member lists them; owners and editors
  ``accept`` or ``reject`` one, audited.
- ``SourceSystemCodeHandler``: the ``changesets`` engine's handler for ``source_system`` items
  (a System Code change, owner-only); ``SourceSystemService`` takes a ``SystemStagedCheck`` and
  refuses a direct code change (409 ``use_change_set``) for a system that has Staging Tables.
- ``SourceRelationshipHandler``: the ``changesets`` engine's handler for
  ``source_relationship`` items: accepting or rejecting a relationship through a Change Set
  (the AI's proposals), with the AI's evidence (reason and query counts) kept on it.
- ``SourceSummaryService``: any member reads a Source System's dashboard (``SourceSummary``: table
  count, documented %, profiled %, relationships and PII found, computed on read) at
  ``GET .../systems/{system_id}/summary``; ``source_analysis`` fills the stage-progress port.
- ``PiiRuleService``: owners add, edit and delete the Workspace's custom PII rules (name
  keywords and/or a regex, a category and a confidence) and switch built-in rules off or on;
  built-in rules are never edited. ``internal.pii.load_rule_set`` feeds them to the name scan
  of every new Snapshot and to value scans; changes are audited (``pii_rule`` entity).
  ``custom_rules_in_text(db, workspace_id, text)`` names the custom rules whose regex
  matches free text (Workspace memory refuses such text, ADR 0010).
- ``check_query``: the AI source query guard (ADR 0002). Given SQL, the engine and a
  ``GuardCatalog`` of the latest Snapshot (``load_guard_catalog`` builds one), it returns
  ``Rejected(reason)`` or a ``SafeQuery``: fully qualified SQL regenerated from the verified
  parse tree, plus which output columns to mask. Run ``SafeQuery.sql``, never the input.
  ``untraceable_views`` lists the views the guard cannot trace (not queryable).
- ``SourceQueryService``: the assistant's ``run_source_query`` (owners and editors, a live
  Connection): guard, read-only run with the statement timeout and a row cap, a per-run
  ``QueryBudget`` of source-query seconds, masking of guard-masked and validator-hit columns, a
  ``value-at-query`` finding on a hit, error text of our own, and an audit entry (``ai``
  channel) without result values. ``personal_columns`` and ``shown_cell`` are its value masking
  and cell shaping, and ``match_name`` the built-in PII name rules, for other code that shows
  table data to the model (the assistant's ``query_file``); ``MASK`` is what a masked cell shows.
- ``RenameService``: members list the rename candidates extraction proposes (``RenameCandidate``);
  owners and editors confirm or reject one, or merge a removed object into an added one, so a
  rename keeps its identity (``RenamedObject``); confirmations and merges are audited.
- ``StagingSourceService``: for the warehouse module (it authorizes first), ``read`` the tables
  staging generation covers (base tables, and views opted in with ``include_view_in_staging``)
  and ``assign_placeholders`` (the stable ``placeholder_no`` of non-Latin names).
  ``source_column_labels`` (in the caller's session, no permission check) names a
  Workspace's source columns ``SYSTEM.schema.table.column`` for the lineage graph.
  ``source_table_names`` (the same) names a Source System's present tables ``schema.table``,
  for checking the tables an AI KPI suggestion is based on; ``workspace_source_table_names``
  names every present Source System's tables ``SYSTEM.schema.table``, for a cross-system one.
- ``SourceSystemService.delete`` soft-deletes a Source System (owners only); for the
  ``deletions`` module (in the caller's session, no permission check):
  ``deleted_source_systems`` / ``deleted_source_system`` read the soft-deleted ones (and
  ``hidden_source_system_ids`` their ids, for hiding what other modules keep for them),
  ``source_system_contents`` (``SourceSystemContents``) counts the Source Objects and
  Snapshots that go with one, and ``purge_source_system`` deletes it for good.
- ``source_system_names`` (in the caller's session, no permission check) maps every Source
  System of a Workspace, deleted or not, to its name: the document index shows each file's.
- ``router``: ``GET|PUT /workspaces/{workspace_id}/systems/{system_id}/connection``,
  ``POST .../connection/test``, ``POST .../systems/{system_id}/extractions``,
  ``GET .../systems/{system_id}/snapshots[/{snapshot_id}]``,
  ``GET .../systems/{system_id}/schema[/search]``,
  ``GET .../systems/{system_id}/import[/template]``, ``POST .../import/validate``,
  ``POST .../import/upload``, ``POST .../import/connection-requests``,
  ``PATCH .../systems/{system_id}/tables/{table_id}[/columns/{column_id}]``,
  ``GET|POST .../systems/{system_id}/catalog-suggestions``,
  ``GET .../catalog-suggestions/items``,
  ``POST .../catalog-suggestions/accept|accept-all|accept-edited|reject``,
  ``GET .../systems/{system_id}/pii-findings``,
  ``GET|POST .../systems/{system_id}/pii-columns``,
  ``POST .../systems/{system_id}/pii-columns/{column_id}/accept|reject|accept-rejected|remove``,
  ``POST .../systems/{system_id}/pii-scans``,
  ``POST .../systems/{system_id}/relationship-inference``,
  ``GET .../systems/{system_id}/relationships``,
  ``POST .../systems/{system_id}/relationships/{relationship_id}/accept|reject``,
  ``GET|POST /workspaces/{workspace_id}/pii-rules``, ``PATCH|DELETE .../pii-rules/{rule_id}``,
  ``PATCH .../pii-rules/built-in/{rule_id}``,
  ``GET|POST /workspaces/{workspace_id}/systems``,
  ``GET|PATCH|DELETE /workspaces/{workspace_id}/systems/{system_id}``.

Owns the ``source_systems`` and ``connections`` tables, the Source Objects
(``src_db_schemas``, ``src_tables``, ``src_columns``, ``src_routines``) and the Snapshots
(``snapshots``, ``snapshot_*``, ``definition_texts``). ``internal/`` holds the Connector
interface, its PostgreSQL implementation and the Snapshot writer, which other code
reaches only through the service API. Imports ``activity``, ``audit``, ``auth``,
``changesets``, ``jobs``, ``llm`` (the AI PII detection's and relationship guessing's
model) and ``workspaces``.
"""

from fastapi import APIRouter

from .api import router as _systems_router
from .catalog_suggestion_service import (
    CATALOG_SUGGEST_JOB,
    CatalogSuggestion,
    CatalogSuggestionService,
)
from .connection_service import Connection, ConnectionService, ConnectionStatus
from .deletion import (
    SourceSystemContents,
    deleted_source_system,
    deleted_source_systems,
    hidden_source_system_ids,
    purge_source_system,
    source_system_contents,
)
from .dictionary_api import DataDictionaryServiceDep
from .dictionary_service import DataDictionary, DataDictionaryService
from .enhancement_changes import SourceEnhancementHandler
from .enhancement_service import EnhancementService
from .import_service import ImportResult, ImportStatus, SchemaImportService
from .internal.pii import custom_rules_in_text, is_protected, protected_column_ids
from .internal.pii_rules import match_name
from .internal.query_guard import (
    GuardCatalog,
    GuardColumn,
    GuardTable,
    OutputColumn,
    Rejected,
    SafeQuery,
    UntraceableView,
    check_query,
    untraceable_views,
)
from .internal.query_guard_catalog import load_guard_catalog
from .pii_ai_service import PII_AI_JOB, PiiAiDetectService, PiiDocumentSearch
from .pii_rule_api import router as _pii_rules_router
from .pii_rule_service import PiiRuleService
from .pii_scan_service import PII_SCAN_JOB, PiiScanService
from .pii_service import (
    AcceptedPiiColumn,
    PiiFinding,
    PiiService,
    accepted_pii_column_ids,
    accepted_pii_columns,
)
from .profiling_service import PROFILE_JOB, ProfilingService, TableProfile
from .relationship_changes import SourceRelationshipHandler
from .relationship_service import INFER_JOB, Relationship, RelationshipService
from .rename_service import RenameCandidate, RenamedObject, RenameService
from .service import (
    SourceSystem,
    SourceSystemPage,
    SourceSystemService,
    SystemStagedCheck,
    source_system_names,
)
from .snapshot_service import (
    EXTRACT_JOB,
    SearchHit,
    SnapshotContent,
    SnapshotService,
    SnapshotSummary,
    SourceSchema,
)
from .source_query_service import (
    DEFAULT_BUDGET_SECONDS,
    MASK,
    QueryBudget,
    SourceQueryResult,
    SourceQueryService,
    personal_columns,
    shown_cell,
)
from .staging_source_service import (
    StagingColumn,
    StagingSourceService,
    StagingSystem,
    StagingTable,
    source_column_labels,
    source_column_type,
    source_column_types,
    source_table_names,
    workspace_source_table_names,
)
from .summary_service import SourceSummary, SourceSummaryService
from .system_code_change import SourceSystemCodeHandler

router = APIRouter()
router.include_router(_systems_router)
router.include_router(_pii_rules_router)

__all__ = [
    "CATALOG_SUGGEST_JOB",
    "DEFAULT_BUDGET_SECONDS",
    "EXTRACT_JOB",
    "INFER_JOB",
    "MASK",
    "PII_AI_JOB",
    "PII_SCAN_JOB",
    "PROFILE_JOB",
    "AcceptedPiiColumn",
    "CatalogSuggestion",
    "CatalogSuggestionService",
    "Connection",
    "ConnectionService",
    "ConnectionStatus",
    "DataDictionary",
    "DataDictionaryService",
    "DataDictionaryServiceDep",
    "EnhancementService",
    "GuardCatalog",
    "GuardColumn",
    "GuardTable",
    "ImportResult",
    "ImportStatus",
    "OutputColumn",
    "PiiAiDetectService",
    "PiiDocumentSearch",
    "PiiFinding",
    "PiiRuleService",
    "PiiScanService",
    "PiiService",
    "ProfilingService",
    "QueryBudget",
    "Rejected",
    "Relationship",
    "RelationshipService",
    "RenameCandidate",
    "RenameService",
    "RenamedObject",
    "SafeQuery",
    "SchemaImportService",
    "SearchHit",
    "SnapshotContent",
    "SnapshotService",
    "SnapshotSummary",
    "SourceEnhancementHandler",
    "SourceQueryResult",
    "SourceQueryService",
    "SourceRelationshipHandler",
    "SourceSchema",
    "SourceSummary",
    "SourceSummaryService",
    "SourceSystem",
    "SourceSystemCodeHandler",
    "SourceSystemContents",
    "SourceSystemPage",
    "SourceSystemService",
    "StagingColumn",
    "StagingSourceService",
    "StagingSystem",
    "StagingTable",
    "SystemStagedCheck",
    "TableProfile",
    "UntraceableView",
    "accepted_pii_column_ids",
    "accepted_pii_columns",
    "check_query",
    "custom_rules_in_text",
    "deleted_source_system",
    "deleted_source_systems",
    "hidden_source_system_ids",
    "is_protected",
    "load_guard_catalog",
    "match_name",
    "personal_columns",
    "protected_column_ids",
    "purge_source_system",
    "router",
    "shown_cell",
    "source_column_labels",
    "source_column_type",
    "source_column_types",
    "source_system_contents",
    "source_system_names",
    "source_table_names",
    "untraceable_views",
    "workspace_source_table_names",
]
