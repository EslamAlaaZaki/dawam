"""The warehouse module's tables. Private: only this module reads or writes them."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from dawam.platform.db import Base

WORKSPACE_UNIQUE = "uq_data_warehouses_workspace_id"
"""Violated by setting up a Workspace's Data Warehouse a second time."""


class DataWarehouseRecord(Base):
    """A Workspace's Data Warehouse; the row exists once "Set up Data Warehouse" is done."""

    __tablename__ = "data_warehouses"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"), unique=True
    )
    target_platform: Mapped[str] = mapped_column(sa.String(16))
    layer_physical_schemas: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """Layer -> physical schema (dataset) name."""
    naming_rules: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    date_dim_settings: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    set_up_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column()
    """Starts at 1 and goes up by one on every edit (optimistic concurrency, spec §8.3)."""
    score_failed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    """When the latest scoring run failed; ``None`` once a later run succeeds. Written by a
    plain UPDATE, so recording it is not itself a design change that rescores."""
    score_failure_reason: Mapped[str | None] = mapped_column(sa.String(300))
    """A short reason for that failure (the error's type and first line, never a stack trace)."""


TABLE_NAME_UNIQUE = "uq_dw_tables_layer_name"
"""Violated by a table name (any case) another table of the same Layer already has."""
STAGING_SOURCE_UNIQUE = "uq_dw_tables_staging_source_table"
"""Violated by a second Staging Table for one Source Table."""
COLUMN_NAME_UNIQUE = "uq_dw_columns_table_name"
"""Violated by a column name (any case) another column of the same table already has."""

LAYERS = ("staging", "core", "mart")
TABLE_KINDS = ("staging", "fact", "dimension", "bridge", "generated", "other")
FACT_TYPES = ("transactional", "periodic_snapshot", "accumulating_snapshot", "factless")
COLUMN_ROLES = (
    "sk",
    "nk",
    "fk",
    "measure",
    "attribute",
    "degenerate_dimension",
    "audit",
    "scd_valid_from",
    "scd_valid_to",
    "scd_current_flag",
    "row_hash",
)
ADDITIVITIES = ("additive", "semi_additive", "non_additive")
OBJECT_STATUSES = ("present", "deleted")
DELETED = "deleted"
"""A soft-deleted table's ``status`` (spec §7): hidden from the model and the score, listed
as deleted, until an owner confirms the permanent delete."""
DESCRIPTION_MAX_LENGTH = 4000
PII_NOTE_MAX_LENGTH = 1000
GRAIN_MAX_LENGTH = 1000
NAME_MAX_LENGTH = 128
GENERATION_KEY_MAX_LENGTH = 64


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


class DwTableRecord(Base):
    """A table of the DW Schema (spec §6.9 ``DwTable``)."""

    __tablename__ = "dw_tables"
    __table_args__ = (
        sa.Index(
            TABLE_NAME_UNIQUE, "data_warehouse_id", "layer", sa.text("lower(name)"), unique=True
        ),
        sa.Index(
            STAGING_SOURCE_UNIQUE,
            "data_warehouse_id",
            "source_table_id",
            unique=True,
            postgresql_where=sa.text("layer = 'staging'"),
        ),
        sa.CheckConstraint(f"layer IN ({_in(LAYERS)})", name="layer"),
        sa.CheckConstraint(f"kind IN ({_in(TABLE_KINDS)})", name="kind"),
        sa.CheckConstraint(
            f"fact_type IS NULL OR fact_type IN ({_in(FACT_TYPES)})", name="fact_type"
        ),
        sa.CheckConstraint("scd_type IS NULL OR scd_type IN (0, 1, 2)", name="scd_type"),
        sa.CheckConstraint(f"status IN ({_in(OBJECT_STATUSES)})", name="status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE"), index=True
    )
    layer: Mapped[str] = mapped_column(sa.String(16))
    name: Mapped[str] = mapped_column(sa.String(NAME_MAX_LENGTH))
    kind: Mapped[str] = mapped_column(sa.String(16))
    fact_type: Mapped[str | None] = mapped_column(sa.String(24))
    grain: Mapped[str | None] = mapped_column(sa.String(GRAIN_MAX_LENGTH))
    is_aggregate: Mapped[bool] = mapped_column(default=False)
    scd_type: Mapped[int | None] = mapped_column(sa.SmallInteger)
    is_conformed: Mapped[bool] = mapped_column(default=False)
    unknown_member: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """A dimension's unknown member: ``{"surrogate_key": -1, "defaults": {column: value}}``."""
    description: Mapped[str] = mapped_column(sa.String(DESCRIPTION_MAX_LENGTH), default="")
    source_table_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    """A Staging Table's Source Object (``src_tables.id``, a plain id: that table is the
    sources module's); at most one Staging Table per Source Table."""
    review_flags: Mapped[list[dict[str, Any]]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """What generation flagged for review: ``[{"code", "message"}]`` (spec §6.7)."""
    status: Mapped[str] = mapped_column(sa.String(16), default="present", server_default="present")
    """``present``, or ``deleted`` (soft-deleted, see ``DELETED``)."""
    edited_fields: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """The fields a user overrode on a Staging Table or a generated table; regeneration
    reports a change to one as a conflict instead of overwriting it (spec §6.9)."""
    generation_key: Mapped[str | None] = mapped_column(sa.String(GENERATION_KEY_MAX_LENGTH))
    """Issued by DAWAM to every table the AI generator creates; stable across renames."""
    generated: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """The last generated value of each field (provenance, not history). On a Staging
    Table, ``{"source_name"}``: the source table name it was staged from."""
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column()
    """Starts at 1 and goes up by one on every edit (optimistic concurrency, spec §8.3)."""


class DwColumnRecord(Base):
    """A column of a DW Schema table (spec §6.9 ``DwColumn``)."""

    __tablename__ = "dw_columns"
    __table_args__ = (
        sa.Index(COLUMN_NAME_UNIQUE, "table_id", sa.text("lower(name)"), unique=True),
        sa.CheckConstraint(f"role IN ({_in(COLUMN_ROLES)})", name="role"),
        sa.CheckConstraint(
            f"additivity IS NULL OR additivity IN ({_in(ADDITIVITIES)})", name="additivity"
        ),
        sa.CheckConstraint(
            "scd_type_override IS NULL OR scd_type_override IN (0, 1, 2)", name="scd_type_override"
        ),
        sa.CheckConstraint(f"status IN ({_in(OBJECT_STATUSES)})", name="status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    table_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_tables.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(sa.String(NAME_MAX_LENGTH))
    ordinal: Mapped[int] = mapped_column()
    data_type: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """The neutral type: ``{"type", "length", "precision", "scale"}``."""
    is_nullable: Mapped[bool] = mapped_column()
    role: Mapped[str] = mapped_column(sa.String(24))
    additivity: Mapped[str | None] = mapped_column(sa.String(16))
    scd_type_override: Mapped[int | None] = mapped_column(sa.SmallInteger)
    references_table_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("dw_tables.id", ondelete="SET NULL"), index=True
    )
    """The DW table this column references. Deleting that table clears the reference,
    including when both tables are being deleted by the Workspace cascade."""
    role_name: Mapped[str | None] = mapped_column(sa.String(NAME_MAX_LENGTH))
    description: Mapped[str] = mapped_column(sa.String(DESCRIPTION_MAX_LENGTH), default="")
    semantic_type: Mapped[str | None] = mapped_column(sa.String(64))
    pii_note: Mapped[str | None] = mapped_column(sa.String(PII_NOTE_MAX_LENGTH))
    """An optional handling note on a PII-derived column (spec §6.12, story 138)."""
    is_system: Mapped[bool] = mapped_column(default=False)
    """DAWAM maintains it (SCD2 housekeeping): not edited or deleted by hand."""
    source_column_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    """A staging column's Source Object (``src_columns.id``)."""
    review_flags: Mapped[list[dict[str, Any]]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """What generation flagged for review: ``[{"code", "message"}]``."""
    status: Mapped[str] = mapped_column(sa.String(16), default="present", server_default="present")
    """Always ``present``: a column is deleted outright (a Source change removed from the
    source waits in Source changes, ``StagingSourceChangeRecord``, until it is accepted)."""
    edited_fields: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """The fields a user overrode on a staging column (``data_type``, ``is_nullable``) or on a
    generated column (any of its fields)."""
    generation_key: Mapped[str | None] = mapped_column(sa.String(GENERATION_KEY_MAX_LENGTH))
    """Issued by DAWAM to every column the AI generator creates."""
    generated: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """The last generated value of each field. On a staging column, ``{"source_name"}``: the
    source column name it was staged from, so a rename confirmed on the Source schema is a
    Renamed row in Source changes."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column()


class DwIndexRecord(Base):
    """A non-unique index of a Core or Mart table (spec §6.9 ``DwIndex``): one or more of its
    columns, in order (``dw_index_columns``). Only on PostgreSQL, SQL Server and Oracle.
    DAWAM names it from the table and its columns (``ix_<table>_<col>...``), so the name is
    derived, never stored, and follows a rename. Deleting a column deletes every index that
    uses it."""

    __tablename__ = "dw_indexes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    table_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_tables.id", ondelete="CASCADE"), index=True
    )
    edited_fields: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """``columns`` once a user made or changed it: a later run never changes it."""
    generation_key: Mapped[str | None] = mapped_column(sa.String(GENERATION_KEY_MAX_LENGTH))
    """Issued by DAWAM to every index the AI generator creates."""
    generated: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """The last generated value: ``{"columns": [column id, ...]}``."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column()
    """Starts at 1 and goes up by one on every edit (optimistic concurrency, spec §8.3)."""


class DwIndexColumnRecord(Base):
    """One column of an index, at its place in the index's order. By column id, so a column
    rename needs nothing."""

    __tablename__ = "dw_index_columns"

    index_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_indexes.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    """1 for the index's first column."""
    column_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_columns.id", ondelete="CASCADE"), index=True
    )


class DdlFileRecord(Base):
    """A DW table's DDL file (spec §6.9, ADR 0016): rerunnable, in the target platform's
    dialect, kept up to date with the model in the same transaction as every change to it.
    Generated output, not history: a reset rebuilds it from the current design. A table that
    is deleted loses its file."""

    __tablename__ = "dw_ddl_files"

    table_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_tables.id", ondelete="CASCADE"), primary_key=True
    )
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(sa.String(300))
    """``<layer>/<table>.sql``."""
    lines: Mapped[list[dict[str, Any]]] = mapped_column(sa.JSON)
    """The file's lines, by section, each naming what it is about by id
    (``{"section", "op", ...}``); rendered with the table's current names."""
    state: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """What DAWAM last knew of the table: names, types, nullability, keys, indexes, comments,
    unknown-row values, date settings, and the names of its deleted columns."""
    content: Mapped[str] = mapped_column(sa.Text)
    """The file's text, rendered from ``lines`` and ``state``."""
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


MAPPING_TYPES = (
    "direct",
    "hashed",
    "derived",
    "constant",
    "lookup",
    "system",
    "not_in_branch",
    "unmapped",
)
"""``hashed``: an accepted PII column's staging mapping, salted SHA-256 (§6.12)."""
BRANCH_NAME_MAX_LENGTH = 128
EDGE_KINDS = ("value", "uses", "lookup", "kpi")
EDGE_NODE_TYPES = ("src_column", "dw_column", "dw_table", "branch", "kpi")
MAPPING_TEXT_MAX_LENGTH = 4000


class TableMappingRecord(Base):
    """How a Core or Mart table is filled from the Layer below (spec §6.14 ``TableMapping``)."""

    __tablename__ = "table_mappings"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    dw_table_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_tables.id", ondelete="CASCADE"), unique=True
    )
    integration_rule: Mapped[str | None] = mapped_column(sa.String(MAPPING_TEXT_MAX_LENGTH))
    match_keys: Mapped[list[str]] = mapped_column(sa.JSON)
    notes: Mapped[str] = mapped_column(sa.String(MAPPING_TEXT_MAX_LENGTH), default="")
    edited_fields: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """The fields of the table rule a member changed by hand since the AI last wrote it, of
    ``integration_rule``, ``match_keys``:
    a later mapping draft's change to one is marked ⚠ and overwrites it only if accepted."""
    generated: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """What an accepted mapping suggestion last wrote to the table rule; ``None``: a member made
    it."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column()


class MappingBranchRecord(Base):
    """One row-set of a table, combined with the others by UNION ALL (spec §6.14)."""

    __tablename__ = "mapping_branches"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    table_mapping_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("table_mappings.id", ondelete="CASCADE"), index=True
    )
    ordinal: Mapped[int] = mapped_column()
    name: Mapped[str] = mapped_column(sa.String(BRANCH_NAME_MAX_LENGTH))
    driving_input: Mapped[str] = mapped_column(sa.Text)
    """The branch's driving table, in the target dialect (a table of the Layer below)."""
    joins: Mapped[str] = mapped_column(sa.Text, default="")
    filters: Mapped[str] = mapped_column(sa.Text, default="")
    group_by: Mapped[str | None] = mapped_column(sa.Text)
    having: Mapped[str | None] = mapped_column(sa.Text)
    edited_fields: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """The fields of the branch a member changed by hand since the AI last wrote it, of
    ``driving_input``, ``joins``, ``filters``, ``group_by``, ``having``:
    a later mapping draft's change to one is marked ⚠ and overwrites it only if accepted."""
    generated: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """What an accepted mapping suggestion last wrote to the branch; ``None``: a member made
    it."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column()


COLUMN_MAPPING_UNIQUE = "uq_column_mappings_column_branch"
TABLE_LEVEL_MAPPING_UNIQUE = "uq_column_mappings_table_level"


class ColumnMappingRecord(Base):
    """One target column's mapping from the Layer below (spec §6.14 ``ColumnMapping``);
    per branch, or table-level when ``branch_id`` is null."""

    __tablename__ = "column_mappings"
    __table_args__ = (
        sa.CheckConstraint(f"mapping_type IN ({_in(MAPPING_TYPES)})", name="mapping_type"),
        sa.Index(COLUMN_MAPPING_UNIQUE, "dw_column_id", "branch_id", unique=True),
        sa.Index(
            TABLE_LEVEL_MAPPING_UNIQUE,
            "dw_column_id",
            unique=True,
            postgresql_where=sa.text("branch_id IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    table_mapping_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("table_mappings.id", ondelete="CASCADE"), index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("mapping_branches.id", ondelete="CASCADE"), index=True
    )
    dw_column_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("dw_columns.id", ondelete="CASCADE")
    )
    mapping_type: Mapped[str] = mapped_column(sa.String(16))
    rule_text: Mapped[str] = mapped_column(sa.String(MAPPING_TEXT_MAX_LENGTH), default="")
    sql_expression: Mapped[str] = mapped_column(sa.Text, default="")
    """In the target platform's dialect; the master of the mapping's inputs."""
    lookup: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """A ``lookup`` mapping's ``{"nk_inputs": [table.column], "as_of_input"?, "unknown_key"}``;
    the dimension is the column's ``references_table_id``, not stored twice."""
    validation: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """``{"unparsed": bool, "errors": [{"code", "message"}]}``."""
    edited_fields: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """The fields of the mapping a member changed by hand since the AI last wrote it, of
    ``mapping_type``, ``sql_expression``, ``lookup``, ``rule_text``:
    a later mapping draft's change to one is marked ⚠ and overwrites it only if accepted."""
    generated: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """What an accepted mapping suggestion last wrote to the mapping; ``None``: a member made
    it."""
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column()


class LineageEdgeRecord(Base):
    """An edge of the lineage graph, derived from a mapping's SQL on every save (§6.14)."""

    __tablename__ = "lineage_edges"
    __table_args__ = (
        sa.CheckConstraint(f"kind IN ({_in(EDGE_KINDS)})", name="kind"),
        sa.CheckConstraint(f"from_type IN ({_in(EDGE_NODE_TYPES)})", name="from_type"),
        sa.CheckConstraint(f"to_type IN ({_in(EDGE_NODE_TYPES)})", name="to_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(sa.String(8))
    from_type: Mapped[str] = mapped_column(sa.String(16))
    from_id: Mapped[uuid.UUID] = mapped_column(index=True)
    to_type: Mapped[str] = mapped_column(sa.String(16))
    to_id: Mapped[uuid.UUID] = mapped_column(index=True)
    mapping_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("column_mappings.id", ondelete="CASCADE"), index=True
    )
    branch_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("mapping_branches.id", ondelete="CASCADE"), index=True
    )
    """Set on the ``uses`` edges of a branch's own joins, filters, GROUP BY and HAVING."""


class ScoreRunRecord(Base):
    """One summary row per scoring run, for the trend (spec §6.11 ``ScoreRun``)."""

    __tablename__ = "score_runs"
    __table_args__ = (sa.Index("ix_score_runs_dw_created_at", "data_warehouse_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE")
    )
    score: Mapped[float | None] = mapped_column(sa.Float)
    """``None``: nothing in Core or Mart to score."""
    grade: Mapped[str | None] = mapped_column(sa.String(1))
    per_layer: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """Layer -> ``{"score": float | None, "grade": str | None, "tables": int}``."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class ScoreCheckResultRecord(Base):
    """The latest run's result of one check on one object; replaced on every run."""

    __tablename__ = "score_check_results"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE"), index=True
    )
    check_code: Mapped[str] = mapped_column(sa.String(64))
    severity: Mapped[str] = mapped_column(sa.String(8))
    layer: Mapped[str] = mapped_column(sa.String(16))
    object_type: Mapped[str] = mapped_column(sa.String(16))
    """``table`` or ``column``."""
    object_id: Mapped[uuid.UUID] = mapped_column()
    table_id: Mapped[uuid.UUID] = mapped_column()
    """The table the object is, or belongs to."""
    object_name: Mapped[str] = mapped_column(sa.String(300))
    passed: Mapped[bool] = mapped_column()
    message: Mapped[str] = mapped_column(sa.String(1000), default="")


class AiEvaluationRecord(Base):
    """One AI review of the whole Data Warehouse (spec §6.11 ``AiEvaluation``): its findings,
    and the score and one-line reason per area that code computed from them. Advice only: it
    never touches the Checks score."""

    __tablename__ = "ai_evaluations"
    __table_args__ = (
        sa.Index("ix_ai_evaluations_dw_created_at", "data_warehouse_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE")
    )
    area_scores: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """``{area: {score, reason}}`` for each scored area (``kpis``, ``staging``, ``core``,
    ``mart``); an area with nothing to score is left out."""
    findings: Mapped[list[dict[str, Any]]] = mapped_column(sa.JSON)
    """``{id, title, detail, category, topic, severity, area, table_id, suggestion}`` each,
    high severity first; ``category`` is one of the fixed categories, ``topic`` the AI's own
    label. A finding a member dismissed also has ``dismissed``: ``{by, at, reason,
    review_id}`` (the review it was dismissed in; later reviews copy it). Dismissed findings
    don't count in ``area_scores``."""
    scoring_version: Mapped[int | None]
    """The version of the rule that computed ``area_scores`` from the findings; null for an
    older review whose scores the AI chose."""
    tables_read: Mapped[int]
    kpis_read: Mapped[int]
    truncated: Mapped[bool]
    """The Data Warehouse had more tables than the AI was shown."""
    job_id: Mapped[uuid.UUID | None]
    """The ``ai_review`` job that made it (its id only: the job row may since be gone)."""
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


class DisabledCheckRecord(Base):
    """A score check an owner switched off for the Data Warehouse, with the reason (spec §6.11
    ``DisabledCheck``); the check is left out of the formula and listed apart."""

    __tablename__ = "disabled_checks"

    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE"), primary_key=True
    )
    check_code: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    reason: Mapped[str] = mapped_column(sa.String(500))
    disabled_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("users.id", ondelete="SET NULL")
    )
    disabled_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


SKIP_SOURCES = ("dw_generation", "mapping", "auto_link")
SKIP_LAYERS = ("core", "mart", "kpi")


class SkippedActionRecord(Base):
    """One action a run skipped, so the person can see what it did not do. Each run keeps
    only its latest skips per workspace, source and Layer: a new run deletes the previous
    rows first, so a run that skips nothing clears the list. Dismissing marks the rows
    dismissed for every member; a later run that skips something writes new, undismissed
    rows."""

    __tablename__ = "skipped_actions"
    __table_args__ = (
        sa.CheckConstraint(f"source IN ({_in(SKIP_SOURCES)})", name="source"),
        sa.CheckConstraint(f"layer IN ({_in(SKIP_LAYERS)})", name="layer"),
        sa.Index("ix_skipped_actions_scope", "workspace_id", "source", "layer"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    source: Mapped[str] = mapped_column(sa.String(16))
    """The run that skipped it: ``dw_generation`` (a Core or Mart generation job),
    ``mapping`` (a mapping job) or ``auto_link`` (KPI Auto-link)."""
    layer: Mapped[str] = mapped_column(sa.String(8))
    """``core`` or ``mart`` for a generation or mapping run; ``kpi`` for Auto-link."""
    position: Mapped[int] = mapped_column()
    """The order the run skipped it in."""
    action: Mapped[str] = mapped_column(sa.String(64))
    """What was skipped, e.g. ``add_table``, ``update_column``, ``remove_index``, a mapping
    branch or a KPI link."""
    target: Mapped[str] = mapped_column(sa.Text)
    """The object it targets, as the person reads it, e.g. ``core.dim_customer.email``."""
    object_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid)
    """The id of the object it is about, when it has one (Auto-link: the KPI). A run for
    some objects only replaces their rows by it, and the list reads the KPI's current
    name."""
    reason: Mapped[str] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    dismissed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    """Set when a member dismissed the list; it then stays hidden for everyone."""


SUGGESTION_KINDS = ("table", "date", "column", "index", "change", "conflict", "remove")
SUGGESTION_LAYERS = ("core", "mart")


class DwSuggestionRecord(Base):
    """One change the AI generator suggests for the Core or Mart Layer (spec §6.9 "AI
    generation"): a table to create (with its columns), the built-in date dimension, a column
    to add, or a change to fields of an existing table or column (a ``conflict`` when the
    user edited the field). Pending until an owner or editor accepts it (it is applied as the
    generator's) or rejects it (the row is deleted, nothing is remembered). A new run of the
    Layer, or of one table, replaces its pending rows."""

    __tablename__ = "dw_suggestions"
    __table_args__ = (
        sa.CheckConstraint(f"layer IN ({_in(SUGGESTION_LAYERS)})", name="layer"),
        sa.CheckConstraint(f"kind IN ({_in(SUGGESTION_KINDS)})", name="kind"),
        sa.CheckConstraint("operation IN ('create', 'update', 'delete')", name="operation"),
        sa.Index("ix_dw_suggestions_layer", "data_warehouse_id", "layer"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE")
    )
    layer: Mapped[str] = mapped_column(sa.String(16))
    kind: Mapped[str] = mapped_column(sa.String(16))
    """``table``, ``date`` (the built-in date dimension), ``column``, ``index`` (an index
    of an existing table), ``change`` or ``conflict`` (a change to a field the user
    edited; a rename and its changes are one row), or ``remove`` (a table, a column or an
    index to remove, with its reason)."""
    position: Mapped[int] = mapped_column()
    """The order the run proposed it in: dimensions before the facts that need them."""
    table_id: Mapped[uuid.UUID] = mapped_column(index=True)
    """The table it is about: an existing one, or the id a new table gets on accept (a plain
    id: the table may not exist yet)."""
    table_name: Mapped[str] = mapped_column(sa.String(NAME_MAX_LENGTH))
    column_name: Mapped[str | None] = mapped_column(sa.String(NAME_MAX_LENGTH))
    """The column a ``column`` row adds, or a column change is about."""
    object_type: Mapped[str] = mapped_column(sa.String(16))
    """``dw_table``, ``dw_column`` or ``dw_index``: the handler that applies it."""
    operation: Mapped[str] = mapped_column(sa.String(8))
    object_id: Mapped[uuid.UUID | None] = mapped_column()
    """The table or column an update changes."""
    payload: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """What the handler applies: a table or column create, or the changed fields."""
    base_values: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """An update's fields as they were when suggested; it is stale once one changed."""
    depends_on: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """The ids of the pending suggestions it needs accepted first (a dimension its foreign
    key points to)."""
    job_id: Mapped[uuid.UUID | None] = mapped_column()
    """The run that suggested it."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


MAPPING_SUGGESTION_KINDS = ("branch", "mapping", "rule", "change", "conflict")


class MappingSuggestionRecord(Base):
    """One change an AI mapping draft suggests for a Core or Mart table (spec §6.9 "AI
    generation", story 101): a new branch with its column mappings (``branch``), a mapping
    of a column that is unmapped in an existing branch (``mapping``), the table's integration
    rule and match keys (``rule``), or a different value for a mapping or table rule
    (``change``; ``conflict`` when a member edited it by hand). Waiting until an owner or
    editor accepts it (applied as the AI's) or rejects it (the row is deleted, nothing is
    remembered). A new run of the Layer, or of some tables, replaces their waiting rows."""

    __tablename__ = "mapping_suggestions"
    __table_args__ = (
        sa.CheckConstraint(f"layer IN ({_in(SUGGESTION_LAYERS)})", name="layer"),
        sa.CheckConstraint(f"kind IN ({_in(MAPPING_SUGGESTION_KINDS)})", name="kind"),
        sa.Index("ix_mapping_suggestions_layer", "data_warehouse_id", "layer"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE")
    )
    layer: Mapped[str] = mapped_column(sa.String(16))
    kind: Mapped[str] = mapped_column(sa.String(16))
    """``branch``, ``mapping``, ``rule``, ``change`` or ``conflict``."""
    position: Mapped[int] = mapped_column()
    """The order the run suggested it in."""
    table_id: Mapped[uuid.UUID] = mapped_column(index=True)
    """The Core or Mart table it is about (a plain id: rows outlive nothing they point at,
    the stale check on accept sees a table that is gone)."""
    table_name: Mapped[str] = mapped_column(sa.String(NAME_MAX_LENGTH))
    branch_name: Mapped[str | None] = mapped_column(sa.String(BRANCH_NAME_MAX_LENGTH))
    """The branch it creates or changes a mapping of; none for a table rule."""
    column_name: Mapped[str | None] = mapped_column(sa.String(NAME_MAX_LENGTH))
    """The column whose mapping it adds or changes."""
    payload: Mapped[dict[str, Any]] = mapped_column(sa.JSON)
    """What accepting applies: the branch and its mappings, a column's mapping, or the
    integration rule and match keys."""
    base_values: Mapped[dict[str, Any] | None] = mapped_column(sa.JSON)
    """What it changes as it was when suggested; it is stale once that changed."""
    depends_on: Mapped[list[str]] = mapped_column(
        sa.JSON, default=list, server_default=sa.text("'[]'")
    )
    """The ids of the waiting suggestions it needs accepted first (a table rule needs the new
    branches it combines)."""
    job_id: Mapped[uuid.UUID | None] = mapped_column()
    """The run that suggested it."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


SOURCE_CHANGE_KINDS = (
    "new_table",
    "new_column",
    "removed_table",
    "removed_column",
    "retyped",
    "now_nullable",
    "now_not_null",
    "renamed",
)
SOURCE_CHANGE_STATUSES = ("waiting", "rejected")
SOURCE_CHANGE_TEXT_MAX_LENGTH = 300


class StagingSourceChangeRecord(Base):
    """One change a Source System's latest Snapshot made that Staging has not taken yet
    (spec §6.7, Staging > Mappings > Source changes). It waits until an owner or editor
    accepts it (applied in every Layer at once, then the row goes) or rejects it. What
    accepting does downstream is never stored: it is computed when asked for."""

    __tablename__ = "staging_source_changes"
    __table_args__ = (
        sa.CheckConstraint(f"kind IN ({_in(SOURCE_CHANGE_KINDS)})", name="kind"),
        sa.CheckConstraint(f"status IN ({_in(SOURCE_CHANGE_STATUSES)})", name="status"),
        sa.Index("ix_staging_source_changes_system", "data_warehouse_id", "source_system_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    data_warehouse_id: Mapped[uuid.UUID] = mapped_column(
        sa.ForeignKey("data_warehouses.id", ondelete="CASCADE")
    )
    source_system_id: Mapped[uuid.UUID] = mapped_column()
    """The Source System (``source_systems.id``, a plain id: it is the sources module's)."""
    snapshot_id: Mapped[uuid.UUID] = mapped_column()
    """The Snapshot that listed it (``snapshots.id``); a newer one replaces the system's rows."""
    snapshot_taken_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(sa.String(16))
    """``new_table``, ``new_column``, ``removed_table``, ``removed_column``, ``retyped``,
    ``now_nullable``, ``now_not_null`` or ``renamed`` (a column)."""
    status: Mapped[str] = mapped_column(sa.String(16), default="waiting")
    """``waiting``, or ``rejected``: kept only so that listing the same Snapshot again does
    not bring it back; the next Snapshot lists it again if the source still differs."""
    source_table_id: Mapped[uuid.UUID] = mapped_column()
    """The Source Table (``src_tables.id``)."""
    source_column_id: Mapped[uuid.UUID | None] = mapped_column()
    """The source column (``src_columns.id``); none for a table change."""
    dw_table_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("dw_tables.id", ondelete="CASCADE"), index=True
    )
    """The Staging Table it changes; none for a new table."""
    dw_column_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.ForeignKey("dw_columns.id", ondelete="CASCADE"), index=True
    )
    """The staging column it changes; none for a new column or a table change."""
    object_label: Mapped[str] = mapped_column(sa.String(SOURCE_CHANGE_TEXT_MAX_LENGTH))
    """The Staging object as it is (or will be named): ``table`` or ``table.column``."""
    before: Mapped[str | None] = mapped_column(sa.String(SOURCE_CHANGE_TEXT_MAX_LENGTH))
    """What Staging has now, as shown (e.g. ``decimal(12,2)``); none for an addition."""
    after: Mapped[str | None] = mapped_column(sa.String(SOURCE_CHANGE_TEXT_MAX_LENGTH))
    """What the source has now, as shown; none for a removal."""
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
