# DAWAM

DAWAM (Data Analysis & Warehouse Architecture Modeler) helps teams analyse source systems and design a data warehouse from them, with every design artifact traceable back to the real source schema.

## Language

### Containers

**Workspace**:
The top-level container a team works in. Holds one or more Source Systems and one Data Warehouse, plus the members and everything produced along the way.
_Avoid_: Project

**Archived**:
A Workspace state in which it is read-only: reads and exports still work, every change is refused until an owner or admin unarchives it. Distinct from deleted, which is permanent.
_Avoid_: Closed, frozen

**Notification**:
A message addressed to one user (one row per recipient), shown as unread in the header until read, e.g. that a Workspace's ownership was reassigned. Distinct from the activity feed and the security-event log.
_Avoid_: Alert, toast

**Toast**:
A short-lived on-screen confirmation of the user's own action (e.g. "Saved"), not stored and not addressed to anyone. Errors are never toasts. Distinct from a Notification.
_Avoid_: Notification, flash message

**Source System**:
A logical system being analysed (e.g. "Core Banking", "CRM"). Backed by exactly one database for now.
_Avoid_: Source, application

**System Code**:
A short, identifier-safe code for a Source System (e.g. `cbs`, `crm`), used in generated names instead of its display name. Locked once the system has Staging Tables, which are named after it.
_Avoid_: Prefix, alias

**Data Warehouse**:
The area of a Workspace where the warehouse is designed from the Workspace's Source Systems.
_Avoid_: Target, DW project

### Analysing a source

**Connection**:
Live, read-only access settings for a Source System's database.
_Avoid_: Datasource, link

**Schema Import**:
Loading a Source System's metadata from filled-in template files instead of a live Connection.
_Avoid_: Upload, manual schema

**Source Object**:
The stable identity of a database schema, table, column or routine in a Source System, kept across Snapshots. Descriptions, PII, relationships and mappings attach to it, not to a Snapshot.
_Avoid_: Snapshot column

**Snapshot**:
An immutable, point-in-time capture of a Source System's metadata (tables, columns, keys, indexes, procedures, functions, views), produced by either a Connection extraction or a Schema Import. Its frozen rows point at Source Objects.
_Avoid_: Version, scan

**Source Schema**:
The enhanced picture of a Source System's structure: the latest Snapshot plus discovered and manually added relationships, descriptions and labels added by users and the AI.
_Avoid_: source model

**Data catalog**:
The business documentation on Source Objects: table descriptions, classifications and SCD hints, and column descriptions. Reviewed in the Source schema's Data catalog tab.
_Avoid_: Data dictionary (the XLSX export of it), enhancements (the code's word)

**Catalog suggestion**:
The AI's suggested value for one empty field of the data catalog on one Source Object. Pending until an owner or editor accepts it (as written or edited) or rejects it; it is never a Change Set, and it expires when its Source Object leaves the latest Snapshot. An accepted one shows an AI tag until someone changes the value.
_Avoid_: Catalog entry, AI enhancement

**Database Schema**:
A namespace inside a source database (e.g. `dbo`, `sales`).
_Avoid_: Bare "schema" (ambiguous with Source Schema and DW Schema)

### Designing the warehouse

**DW Modeling**:
The activity of designing the warehouse's tables from the Source Schemas and KPIs.
_Avoid_: Target design

**DW Schema**:
The result of DW Modeling: the warehouse's facts, dimensions, attributes and relationships, across all Layers.
_Avoid_: DW Model, target model, target schema

**Layer**:
A tier of the Data Warehouse: `staging`, `core` or `mart`. Each Layer has its own part of the DW Schema, its own mappings from the Layer below, and its own evaluation.
_Avoid_: Target schema, zone

**Staging Table**:
A DW Schema table in the `staging` Layer that mirrors one source base table (or a source view the user opted in), named `stg_<system code>_<database schema>_<table>`.
_Avoid_: Landing table, raw table

**Generated Table**:
A DW Schema table DAWAM builds without any source input, such as the date dimension (with optional Hijri and fiscal attributes).
_Avoid_: Static table, seed

**Unknown Member**:
The row every dimension carries (surrogate key `-1`) for facts whose dimension key is missing or not yet known.
_Avoid_: Default row, dummy row

**Mapping Branch**:
One row-set inside a table's mapping, with its own driving table, joins, filters and column expressions; a table's branches are combined with UNION ALL, typically one per Source System.
_Avoid_: Sub-mapping, source path

**Lookup**:
How a Core fact's foreign key is filled: finding the matching dimension row by natural key (and date, for SCD2), falling back to the Unknown Member.
_Avoid_: Join (a join belongs to a Mapping Branch), FK mapping

**KPI**:
A business metric with an agreed definition and formula, entered by a user or suggested by the AI (and labelled as AI-generated). Belongs to a Source System, or to the Data Warehouse when it spans systems.
_Avoid_: Metric, measure (a measure is a DW Schema column)

**KPI review state**:
Whether a KPI counts: **live** (added by hand), **suggested** (an AI suggestion waiting for an owner or editor), **accepted** or **rejected** (rejected, or accepted and later deleted: "removed"). Only live and accepted KPIs, the **KPIs tab**, count anywhere else.
_Avoid_: KPI status, draft suggestion

### Working with the AI

**Conversation**:
A thread of messages between members and the AI assistant inside a Workspace. Private to the member who started it until they share it with the Workspace; in a shared one, Owners and Editors may post and Viewers only read.
_Avoid_: Chat, thread, session

**Model Role**:
What a registered model may be used for: `agent`, `light`, `embedding`, `vision` (reading scanned pages and images) or `rerank` (reordering search results). An admin enables any combination per model; a model with no role cannot be used anywhere.
_Avoid_: Model type, capability

**Workspace Models**:
The models a Workspace uses, chosen by its owner from the models enabled for each Model Role: one embedding model, one or more agent and light models with one of each marked as the Workspace's default, and optionally one vision and one rerank model. Every per-message pick in a Conversation comes from the Workspace's agent models.
_Avoid_: Allowed Models (the former admin-set list it replaces), approved list

### Changing things

**Asset**:
Anything in a Workspace that a user or the AI can edit: the Source Schema's enhancements, a KPI, a DW Schema table, a Layer's table mapping, a document or file. Changes are forward-only; there is no revert.
_Avoid_: Object, artifact, item

**Change Set**:
A group of proposed changes to Assets, shown as a diff and applied only after a user accepts some or all of it. Produced by the AI assistant; a new Snapshot lists Source changes instead, and what a change reaches downstream is applied at once, never proposed (Propagation). DW generation, mapping drafts and Auto-link are not Change Sets: they end in DW suggestions, mapping suggestions and link suggestions. KPI links are no longer produced as Change Sets.
_Avoid_: Patch, proposal, suggestion

**DW index**:
A non-unique index of a Core or Mart table: one or more of its columns, in order, named by DAWAM (`ix_<table>_<col>...`). Only on PostgreSQL, SQL Server and Oracle. A run never removes or changes one.
_Avoid_: Index name chosen by the user or the AI

**DW suggestion**:
One change a DW generation run proposes for the Core or Mart Layer: Add (a table, the date dimension, a column or an index), Change, Rename, Rename + Change, or Remove (with its **Also removes**). It waits in that Layer's Model > Suggested until an owner or editor accepts it (applied as the generator's) or rejects it (deleted, nothing remembered). A ⚠ marks one that overwrites a member's hand edit. A new run of the Layer replaces the pending ones. Generation is change-only: the AI sends actions for what changes, and an empty answer means "No changes suggested".
_Avoid_: Generation Change Set, generation item

**Mapping suggestion**:
One change a mapping draft run proposes for a Core or Mart table (a new branch with its column mappings, a mapping for an unmapped column, a table rule of integration rule and match keys, or a change to a mapping, with a ⚠ when it overwrites one a member wrote or edited), waiting in that Layer's Mappings > Suggested until an owner or editor accepts it (applied as the AI's) or rejects it (deleted, nothing remembered). A new run of the Layer replaces the waiting ones; a run of some tables replaces only theirs.
_Avoid_: Mapping draft Change Set, draft item

**Suggested file**:
A file the Assistant wrote (new, or replacing one of the same name), waiting in a file area's Documents > Suggested until an owner or editor accepts it (saved overwriting, no history, then indexed; Origin **AI generated**, an updated uploaded file stays **Uploaded**) or rejects it (deleted, nothing remembered). Its Action is **Added**, **Updated** or **Out of date** (only rejectable), worked out each time rows are read. A newer one for the same name in the same Source replaces the pending one. Files a member produces with a UI button save directly (Origin **Generated**).
_Avoid_: File Change Set, file proposal

**Skipped action**:
An action of a DW generation run, a mapping run or KPI Auto-link that DAWAM did not keep (invalid, or depending on one that is), stored with its target and reason. The AI gets up to 3 fix rounds to correct them; what stays skipped is listed in a collapsed Skipped section of the Layer's Suggested tab (Link suggestions for Auto-link) until a later run replaces it or a member dismisses it, which hides it for everyone. In a mapping run the branch is the unit of a skip; in Auto-link, the KPI.
_Avoid_: Conflict, failed suggestion

**Out of date**:
A waiting suggestion whose target changed or is gone since the run, found when the list is read. It shows the reason and offers Reject only; accepting it is refused (409 `suggestion_stale`).
_Avoid_: Stale (in the UI), Conflict

**Also removes**:
What accepting a Remove suggestion takes along, listed on its row: for a table, its columns and indexes, the foreign keys other tables have to it, its mapping and the mappings that read its columns, and the KPI links on them. Editors may accept it; the table goes to Deleted items.

**Protected Column**:
A source column flagged sensitive, or with a suggested or accepted PII finding. Its values never reach the AI or DAWAM's storage.
_Avoid_: PII column (narrower), sensitive column (narrower)

**Propagation**:
Applying what a structural change (rename, type change, now nullable, delete…) reaches downstream at once, with the change itself: direct copies follow it up the chain, derived mappings are rewritten or unmapped (a kept column whose input changed is only listed as Needs review, nothing stored), and KPIs based on a deleted input become Not linked. Nothing is proposed and nothing waits for review; Activity records it. Readers are found through lineage edges.
_Avoid_: Cascade, sync (sync means following a new Snapshot), propagation Change Set, Fix impacts (both gone)

**Source change**:
One thing a Source System's latest Snapshot changed for Staging (New table, New column, Removed table, Removed column, Type changed, Now nullable, Now NOT NULL, Renamed), waiting in Staging > Mappings > Source changes until an owner or editor accepts it (applied in Staging, with what it reaches in Core, Mart and KPIs at once; a removal is confirmed first) or rejects it (kept out until the next Snapshot). A newer Snapshot replaces the waiting rows. A Removed column next to a New column of the same table, or a Removed table next to a New table of the same schema, can be marked as a rename.
_Avoid_: Sync Change Set, drop removed, `source_removed` (on a Staging object)

**Direct copy**:
A downstream column mapped `direct` from a column, followed up the chain Staging → Core → Mart. A delete in the UI keeps it and removes only its mapping; a source removal deletes it.

**Not linked** (KPI):
A KPI with no links and no formula. A delete makes the KPIs based on the deleted input Not linked.
