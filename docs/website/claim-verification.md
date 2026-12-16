# Website claim verification

Every claim on [the product page](../../site/index.html), with the code that backs it. The examples on the page (table names, numbers, SQL, the Assistant's wording) use the [Rimal Retail sample](../../samples/retail/README.md) and illustrate real workflows. Backend paths are below `backend/src/dawam/modules/`; frontend components are in `frontend/src/workspaces/`.

## Hero and Assistant steps

| Claim | Who does it | Evidence |
|---|---|---|
| Connects to PostgreSQL, SQL Server, MySQL and Oracle, or a schema file | DAWAM | `sources/connection_service.py`, `sources/internal/{postgres,sqlserver,mysql,oracle,schema_import}.py`, `sources/import_service.py` |
| Describes tables and columns, fills only empty fields | AI | `sources/catalog_suggestion_service.py`, `DataCatalogReview.tsx` |
| Finds undeclared joins | Rules and AI | `sources/relationship_service.py`, `sources/relationship_ai.py`, `RelationshipReview.tsx` |
| Flags PII | Rules and AI | `sources/{pii_rule_service,pii_scan_service,pii_ai_service}.py`, `sources/internal/pii_rules.py` (Saudi national ID, Iqama, IBAN, Arabic names) |
| Suggests KPIs, drops ones the data can't compute | AI | `assistant/kpi_suggestions.py`, `suggest_kpis` in `assistant/internal/tools.py` |
| Generates Staging | DAWAM | `warehouse/staging_service.py` |
| Drafts Core and Mart (Kimball), covering open KPIs | AI | `assistant/dw_generation.py` (`kpi_gaps`) |
| Drafts column mappings | AI | `assistant/mapping_drafts.py`, `warehouse/mapping_suggestions.py`, `MappingSuggestedTab.tsx` |
| Reviews the design: findings by severity with a suggested fix; re-review marks fixed findings | AI | `assistant/ai_review.py` (`severity`, `suggestion`, statuses `fixed`, `was_wrong`, `still_open`), `AiReviewPanel.tsx` |
| Writes a gaps and enhancements report as a suggested file | AI | `generate_file` in `assistant/internal/tools.py`, `files/service.py` |
| Everything waits in a Suggested tab to accept or reject | DAWAM | `warehouse/{suggestion_api,mapping_suggestion_api}.py`, `kpis/link_suggestion_api.py`, `sources/catalog_suggestion_api.py` |
| A Workspace can run with no model | DAWAM | `llm/workspace_ai.py`, `llm/workspace_ai_api.py`, `WorkspaceAiControls.tsx` (1.8.0) |

## Stages

| Stage | Claim | Evidence |
|---|---|---|
| 1 Discover sources | Profiling, ER diagram, relationships, PII, documents next to the schema | `sources/profiling_service.py`, `SourceErDiagram.tsx`, `files/{service,link_service}.py` |
| 2 Define KPIs | KPIs per system or across the warehouse, coverage states, formulas linked to columns | `kpis/{service,links,formula_check}.py`, `assistant/kpi_auto_link.py` |
| 3 Design the model | Facts, dimensions, SCD, indexes, diagrams; mappings with SQL, lookups, joins, filters; fiscal and Hijri date attributes; user overrides kept | `warehouse/{model_service,indexes,calendar,mapping_service}.py`, `ModelDiagram.tsx` |
| 4 Review quality | Rule-based Checks scored per warehouse, Layer and table with fix hints; KPI checks; AI review dismiss and restore; reports | `warehouse/{score_checks,scoring,score_service}.py`, `KpiChecksPanel.tsx`, `warehouse/score_export_api.py`, `assistant/ai_review_report.py` |
| 5 Deliver | DDL for PostgreSQL, SQL Server, Oracle, Snowflake and BigQuery; XLSX/CSV mapping sheets; HTML or Markdown documentation pack | `warehouse/{ddl,ddl_service,ddl_api,mapping_export}.py`, `docpack/service.py` |
| 6 Evolve with change | Snapshot comparison with renames; impact on Staging, Core, Mart, mappings and KPI formulas; accept or reject per change; activity log | `sources/{snapshot_service,rename_service}.py`, `warehouse/{source_changes,downstream}.py`, `kpis/downstream.py`, `propagation/service.py`, `activity/service.py` |

## Other sections

| Claim | Evidence |
|---|---|
| The Assistant reads schema, statistics, documents and lineage through tools and answers in the user's language | `assistant/internal/{agent,tools}.py` |
| The Assistant can draw a star schema in the chat | `assistant/internal/diagrams.py` |
| Column and KPI lineage in both directions; PII followed into the warehouse; exportable inventory | `lineage/{service,pii_inventory,pii_inventory_api}.py`, `warehouse/pii_propagation.py` |
| Ollama, vLLM, SGLang, OpenAI, Anthropic, Gemini, Azure OpenAI, Bedrock | `llm/internal/adapters.py` |
| Per-Workspace sharing rules for profiles, documents and samples; internal-only routing; budgets | `llm/workspace_ai.py`, `AiSettingsPanel.tsx`, `llm/role_service.py` |
| Owner, Editor and Viewer roles; comments, mentions, notifications; audit trail | `workspaces/service.py`, `collaboration/service.py`, `notifications/service.py`, `audit/service.py` |
| Arabic documents and PII rules; Hijri calendar | `sources/internal/pii_rules.py`, `files/internal/parsing.py`, `warehouse/calendar.py` |
| AGPL-3.0 | `LICENSE` |
| Deployment options and install steps | `deploy/README.md` (methods 1, 2, 4, 5 and the GPU setups), `.env.example` |

Not claimed: dbt projects and load artifacts (planned, `docs/spec.md` §2.2 stage 4).
