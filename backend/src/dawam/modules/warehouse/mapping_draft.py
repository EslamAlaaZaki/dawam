"""AI mapping drafts (spec §6.9 "AI generation", story 101): what a Draft Core mappings or
Draft Mart mappings run (or Redraft mappings of a table) reads, and how its answer is checked.

``MappingDraftService.inputs`` reads what the drafter needs for the target tables (their
columns and what is mapped already, the existing branches and the table rule, and the columns
of the Layer below) and ``plan`` checks the model's answer: per table its branches, their
column mappings (and lookups) and, for a table fed by two or more branches, the integration
rule and match keys. The model names tables and columns; DAWAM maps them back to ids. Every
branch, mapping and match key is checked exactly as a save checks it (the SQL parses, every
input is a column of the Layer below, a lookup names the dimension's natural-key inputs).

The branch is the unit of a skip (#702): a branch that fails any check, one bad column
included, is skipped whole with the reason, and so is what depends on it (the table's rule).
A table that can't be drafted is skipped. The answer is never refused as a whole. Nothing is
stored here: ``MappingSuggestionService.replace`` turns the plan into suggestions.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError

from .lineage_sql import ParsedExpression
from .mapping_service import SOURCE_LAYER, MappingService, aggregate_errors, is_system_column
from .model_service import MODEL_LAYERS
from .skipped_actions import SkippedAction
from .tables import (
    MAPPING_TEXT_MAX_LENGTH,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    MappingBranchRecord,
    TableMappingRecord,
)

logger = logging.getLogger(__name__)

MAX_INPUT_TABLES = 10
"""Target tables whose inputs are read at once; a bigger request is read in turns."""
MAX_REQUEST_TABLES = 100
"""Target tables one request (a job) covers."""
MAX_SOURCE_TABLES = 300
MAX_SOURCE_COLUMNS = 120
_BRANCH_KEYS = ("name", "driving_input", "joins", "filters", "group_by", "having")


@dataclass(frozen=True)
class DraftColumn:
    """A column's mapping as the model describes it."""

    column: str
    mapping_type: str
    sql_expression: str = ""
    rule_text: str = ""
    lookup: Mapping[str, Any] | None = None
    """A Core fact FK's ``{nk_inputs: [staging_table.column], as_of_input?}``."""


@dataclass(frozen=True)
class DraftBranch:
    name: str
    driving_input: str
    joins: str = ""
    filters: str = ""
    group_by: str | None = None
    having: str | None = None
    columns: Sequence[DraftColumn] = ()


@dataclass(frozen=True)
class DraftTable:
    table: str
    """The target table's name, optionally ``layer.name``."""
    branches: Sequence[DraftBranch] = ()
    integration_rule: str | None = None
    """How the table's branches combine, in plain language (two or more branches only)."""
    match_keys: Sequence[str] = ()
    """The columns that identify one row across the branches."""
    unreadable: Sequence[tuple[str, str]] = ()
    """Branches the model sent that could not be read: ``(name, why)``; they are skipped."""
    rule_unreadable: str | None = None
    """Why the table rule the model sent could not be read; it is skipped."""


@dataclass(frozen=True)
class DraftNote:
    code: str
    object: str
    message: str


@dataclass(frozen=True)
class PlannedBranch:
    """A drafted branch: its checked fields and column mappings (``column_id``,
    ``column_name``, ``mapping_type``, ``rule_text``, ``sql_expression``, ``lookup``)."""

    values: dict[str, Any]
    columns: list[dict[str, Any]]
    exists: bool
    """A branch of that name exists: only its column mappings are compared."""


@dataclass(frozen=True)
class PlannedTable:
    table_id: uuid.UUID
    layer: str
    name: str
    branches: list[PlannedBranch]
    rule: dict[str, Any] | None = None
    """``{integration_rule, match_keys}`` for a table fed by two or more branches."""
    skipped: tuple[SkippedAction, ...] = ()
    """What of its draft was skipped: branches, the rule, or the table itself."""


@dataclass(frozen=True)
class MappingDraftPlan:
    tables: list[PlannedTable]
    notes: list[DraftNote] = field(default_factory=list)
    skipped: list[SkippedAction] = field(default_factory=list)
    """Drafts of tables that could not be drafted at all (unknown, DAWAM's, drafted twice)."""

    def all_skipped(self) -> list[SkippedAction]:
        return [*self.skipped, *(s for t in self.tables for s in t.skipped)]


def _invalid(message: str, problems: Sequence[str] = ()) -> ApiError:
    return ApiError(422, "invalid_mapping_draft", message, {"problems": list(problems)})


def _type(data_type: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data_type.items() if v is not None}


class MappingDraftService:
    def __init__(self, engine: sa.Engine, *, workspaces: WorkspaceService) -> None:
        self._engine = engine
        self._workspaces = workspaces
        # The private MappingService SQL helpers (parse, resolve, check a branch) are shared on
        # purpose, so a draft is checked exactly as a save is; they authorize nothing.
        self._helpers = MappingService(engine, workspaces=workspaces, clock=None)  # type: ignore[arg-type]

    # -- reading --------------------------------------------------------------------

    def resolve(
        self,
        user: User,
        workspace_id: uuid.UUID,
        tables: Sequence[str] = (),
        layer: str | None = None,
    ) -> list[tuple[uuid.UUID, str]]:
        """The id and ``layer.name`` of the target tables a request names: ``tables`` (an
        id, a name or ``layer.name``), or every table of ``layer``. Owners and editors. 404
        ``not_set_up``; 422 ``invalid_mapping_draft`` for a name that is no Core or Mart
        table."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._helpers._warehouse(db, workspace_id)
            if layer is not None:
                found = self._layer_tables(db, warehouse, layer)
            else:
                found = [self._target(db, warehouse, name) for name in tables]
            if not found:
                raise _invalid("There is no table to draft mappings for.")
            if len(found) > MAX_REQUEST_TABLES:
                raise _invalid(f"Draft at most {MAX_REQUEST_TABLES} tables in one request.")
            return [(t.id, f"{t.layer}.{t.name}") for t in found]

    def inputs(
        self, user: User, workspace_id: uuid.UUID, tables: Sequence[str] = ()
    ) -> dict[str, Any]:
        """What the drafter reads for the target ``tables`` (owners and editors): each
        table's columns with what is mapped already, its branches, and the columns of the
        Layer below. 404 ``not_set_up``; 422 ``invalid_mapping_draft``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._helpers._warehouse(db, workspace_id)
            targets = [self._target(db, warehouse, name) for name in tables]
            if not targets:
                raise _invalid("Name the tables to draft mappings for.")
            if len(targets) > MAX_INPUT_TABLES:
                raise _invalid(f"Read the inputs of at most {MAX_INPUT_TABLES} tables at a time.")
            layers = {SOURCE_LAYER[t.layer] for t in targets}
            return {
                "platform": warehouse.target_platform,
                "targets": [self._described(db, t) for t in targets],
                "sources": self._sources(db, warehouse, layers),
            }

    def _described(self, db: Session, table: DwTableRecord) -> dict[str, Any]:
        view = self._helpers._view(db, table)
        mapped: dict[uuid.UUID, set[str]] = {}
        for branch in view.branches:
            for c in branch.columns:
                if c.mapping_type != "unmapped":
                    mapped.setdefault(c.column_id, set()).add(branch.name)
        own = {c.id for c in self._helpers._columns(db, table.id) if not is_system_column(c)}
        names = {
            t.id: t.name
            for t in db.scalars(
                sa.select(DwTableRecord).where(
                    DwTableRecord.data_warehouse_id == table.data_warehouse_id
                )
            )
        }
        out: dict[str, Any] = {
            "layer": table.layer,
            "name": table.name,
            "kind": table.kind,
            "maps_from": SOURCE_LAYER[table.layer],
        }
        for name in ("description", "grain", "fact_type", "scd_type"):
            if getattr(table, name):
                out[name] = getattr(table, name)
        if table.is_aggregate:
            out["is_aggregate"] = True
        out["branches"] = [
            {
                "name": b.name,
                "driving_input": b.driving_input,
                "joins": b.joins,
                "filters": b.filters,
                "group_by": b.group_by,
                "having": b.having,
                "mapped": [
                    {
                        "column": c.column_name,
                        "mapping_type": c.mapping_type,
                        "sql_expression": c.sql_expression,
                        **(
                            {"lookup": {k: c.lookup.get(k) for k in ("nk_inputs", "as_of_input")}}
                            if c.lookup
                            else {}
                        ),
                    }
                    for c in b.columns
                    if c.mapping_type not in ("unmapped", "system")
                ],
                "unmapped": sorted(
                    c.column_name
                    for c in b.columns
                    if c.mapping_type == "unmapped" and c.column_id in own
                ),
            }
            for b in view.branches
        ]
        if view.integration_rule or view.match_keys:
            out["integration_rule"] = view.integration_rule
            out["match_keys"] = view.match_keys
        columns = []
        for column in self._helpers._columns(db, table.id):
            if is_system_column(column):
                continue  # DAWAM maps its own columns
            entry: dict[str, Any] = {
                k: v
                for k, v in {
                    "name": column.name,
                    "type": _type(column.data_type),
                    "role": column.role,
                    "nullable": column.is_nullable,
                    "additivity": column.additivity,
                    "description": column.description or None,
                    "references": names.get(column.references_table_id)
                    if column.references_table_id
                    else None,
                }.items()
                if v is not None
            }
            if column.id in mapped:
                entry["mapped_in_branches"] = sorted(mapped[column.id])
            columns.append(entry)
        out["columns"] = columns
        return out

    def _sources(
        self, db: Session, warehouse: DataWarehouseRecord, layers: set[str]
    ) -> list[dict[str, Any]]:
        rows = db.execute(
            sa.select(DwTableRecord, DwColumnRecord)
            .join(DwColumnRecord, DwColumnRecord.table_id == DwTableRecord.id)
            .where(
                DwTableRecord.data_warehouse_id == warehouse.id,
                DwTableRecord.layer.in_(layers),
                DwTableRecord.status == "present",
                DwColumnRecord.status == "present",
            )
            .order_by(DwTableRecord.layer, DwTableRecord.name, DwColumnRecord.ordinal)
        ).all()
        systems = self._staging_systems(db, warehouse) if "staging" in layers else {}
        tables: dict[tuple[str, str], dict[str, Any]] = {}
        for table, column in rows:
            if column.role == "audit" or column.is_system:
                continue
            entry = tables.setdefault(
                (table.layer, table.name),
                {"layer": table.layer, "name": table.name, "kind": table.kind, "columns": []},
            )
            if table.id in systems:  # which system a staging table holds the data of
                entry["source_system"] = systems[table.id]
            if len(entry["columns"]) < MAX_SOURCE_COLUMNS:
                entry["columns"].append(
                    {"name": column.name, "type": _type(column.data_type), "role": column.role}
                )
        return list(tables.values())[:MAX_SOURCE_TABLES]

    @staticmethod
    def _staging_systems(db: Session, warehouse: DataWarehouseRecord) -> dict[uuid.UUID, str]:
        """Each Staging Table's Source System name (the sources module's tables, by SQL)."""
        rows = db.execute(
            sa.text(
                "select t.id, y.name from dw_tables t"
                " join src_tables s on s.id = t.source_table_id"
                " join src_db_schemas d on d.id = s.db_schema_id"
                " join source_systems y on y.id = d.source_system_id"
                " where t.data_warehouse_id = :w and t.layer = 'staging'"
            ),
            {"w": warehouse.id},
        )
        return {i: name for i, name in rows}

    @staticmethod
    def _layer_tables(
        db: Session, warehouse: DataWarehouseRecord, layer: str
    ) -> list[DwTableRecord]:
        if layer not in MODEL_LAYERS:
            raise _invalid("The layer is core or mart.")
        return list(
            db.scalars(
                sa.select(DwTableRecord)
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer == layer,
                    DwTableRecord.status == "present",
                    DwTableRecord.kind != "generated",
                )
                .order_by(DwTableRecord.name)
            )
        )

    @staticmethod
    def _target(db: Session, warehouse: DataWarehouseRecord, name: str) -> DwTableRecord:
        layer, _, bare = name.strip().rpartition(".")
        query = sa.select(DwTableRecord).where(
            DwTableRecord.data_warehouse_id == warehouse.id,
            DwTableRecord.layer.in_(MODEL_LAYERS),
            DwTableRecord.status == "present",
        )
        try:
            query = query.where(DwTableRecord.id == uuid.UUID(name.strip()))
            layer = ""
        except ValueError:
            query = query.where(sa.func.lower(DwTableRecord.name) == bare.lower())
        if layer:
            query = query.where(DwTableRecord.layer == layer.lower())
        found = list(db.scalars(query))
        if not found:
            raise _invalid(f"{name!r} is no Core or Mart table.")
        if len(found) > 1:
            raise _invalid(f"{name!r} is in both Layers; write it as core.{bare} or mart.{bare}.")
        if found[0].kind == "generated":
            raise _invalid(f"{name!r} is maintained by DAWAM; it has no mapping to draft.")
        return found[0]

    # -- planning -------------------------------------------------------------------

    def plan(
        self, user: User, workspace_id: uuid.UUID, drafts: Sequence[DraftTable]
    ) -> MappingDraftPlan:
        """Check the model's ``drafts`` (owners and editors). Nothing is changed, and nothing
        is refused as a whole: each branch is checked on its own and an invalid one is skipped
        whole with the reason (``PlannedTable.skipped``), with the table rule that depends on
        it. A table that can't be drafted (no Core or Mart table, DAWAM's, drafted twice in
        one answer) is skipped in ``MappingDraftPlan.skipped``. A table sent with no branch
        means no changes when it is fully mapped already; otherwise it is skipped."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        notes: list[DraftNote] = []
        planned: list[PlannedTable] = []
        skipped: list[SkippedAction] = []
        with Session(self._engine) as db:
            warehouse = self._helpers._warehouse(db, workspace_id)
            targets: list[tuple[DraftTable, DwTableRecord]] = []
            for draft in drafts:
                try:
                    targets.append((draft, self._target(db, warehouse, draft.table)))
                except ApiError as exc:
                    skipped.append(SkippedAction("table", str(draft.table)[:400], exc.message))
            twice = Counter(t.id for _, t in targets)
            seen: set[uuid.UUID] = set()
            for draft, table in targets:
                where = f"{table.layer}.{table.name}"
                if twice[table.id] > 1:
                    if table.id not in seen:
                        seen.add(table.id)
                        skipped.append(
                            SkippedAction(
                                "table", where, "Drafted twice in one answer; send it once."
                            )
                        )
                    continue
                try:
                    planned.append(self._table_plan(db, warehouse, table, draft, notes))
                except Exception:  # never fail the answer on what DAWAM could not read
                    logger.exception("checking a mapping draft failed", extra={"table": where})
                    db.rollback()
                    skipped.append(SkippedAction("table", where, "DAWAM could not check it."))
        return MappingDraftPlan(planned, notes, skipped)

    def _table_plan(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        draft: DraftTable,
        notes: list[DraftNote],
    ) -> PlannedTable:
        """One table's draft: its valid branches and rule, and what was skipped."""
        where = f"{table.layer}.{table.name}"
        existing = {
            b.name.lower(): b
            for b in db.scalars(
                sa.select(MappingBranchRecord)
                .join(
                    TableMappingRecord,
                    TableMappingRecord.id == MappingBranchRecord.table_mapping_id,
                )
                .where(TableMappingRecord.dw_table_id == table.id)
                .order_by(MappingBranchRecord.ordinal)
            )
        }
        has_rule = bool((draft.integration_rule or "").strip() or draft.match_keys)
        empty = not (draft.branches or draft.unreadable or has_rule or draft.rule_unreadable)
        if empty:
            unfinished = self._unfinished(db, table, existing)
            if unfinished:  # an empty answer means no changes only for a mapped table
                skip = SkippedAction("table", where, unfinished)
                return PlannedTable(table.id, table.layer, table.name, [], None, (skip,))
            return PlannedTable(table.id, table.layer, table.name, [])
        skips: list[SkippedAction] = []
        names = Counter(
            [b.name.strip().lower() for b in draft.branches]
            + [n.strip().lower() for n, _ in draft.unreadable]
        )
        branches: list[PlannedBranch] = []
        for branch in draft.branches:
            key = branch.name.strip().lower()
            target = f"{where}: {branch.name}"
            if names[key] > 1:
                skips.append(
                    SkippedAction("branch", target, f"Two branches are called {branch.name!r}.")
                )
                continue
            problems: list[str] = []
            own: list[DraftNote] = []
            try:
                found = self._branch(db, warehouse, table, branch, existing.get(key), problems, own)
            except ApiError as exc:
                found, problems = None, [exc.message]
            if problems or found is None:
                why = "; ".join(
                    p.removeprefix(f"{where}: {branch.name}").lstrip(".: ") or p for p in problems
                )
                skips.append(SkippedAction("branch", target, why or "It could not be checked."))
                continue
            notes.extend(own)  # a skipped branch's notes are not the model's to act on
            branches.append(found)
        for name, why in draft.unreadable:
            skips.append(SkippedAction("branch", f"{where}: {name}", why))
        rule = None
        if draft.rule_unreadable is not None:
            skips.append(SkippedAction("rule", where, draft.rule_unreadable))
        elif has_rule and skips:
            first = skips[0].target.partition(": ")[2] or skips[0].target
            skips.append(
                SkippedAction("rule", where, f"Depends on a skipped action: branch {first}.")
            )
        else:
            problems = []
            rule = self._rule(db, table, draft, existing, branches, problems, notes)
            if problems:
                skips.append(
                    SkippedAction(
                        "rule", where, "; ".join(p.removeprefix(f"{where}: ") for p in problems)
                    )
                )
        return PlannedTable(table.id, table.layer, table.name, branches, rule, tuple(skips))

    def _unfinished(
        self, db: Session, table: DwTableRecord, existing: Mapping[str, MappingBranchRecord]
    ) -> str | None:
        """Why the table is not fully mapped yet, or None."""
        if not existing:
            return "The table has no branch yet: draft one."
        own = {
            c.id: c.name for c in self._helpers._columns(db, table.id) if not is_system_column(c)
        }
        for branch in existing.values():
            mapped = set(
                db.scalars(
                    sa.select(ColumnMappingRecord.dw_column_id).where(
                        ColumnMappingRecord.branch_id == branch.id,
                        ColumnMappingRecord.mapping_type != "unmapped",
                    )
                )
            )
            left = sorted(n for i, n in own.items() if i not in mapped)
            if left:
                return (
                    f"Branch {branch.name} leaves {', '.join(left)} unmapped: send it with "
                    "them, or not_in_branch."
                )
        return None

    def _rule(
        self,
        db: Session,
        table: DwTableRecord,
        draft: DraftTable,
        existing: Mapping[str, MappingBranchRecord],
        branches: Sequence[PlannedBranch],
        problems: list[str],
        notes: list[DraftNote],
    ) -> dict[str, Any] | None:
        """The table rule, checked as a save checks it; only for two or more branches."""
        rule = (draft.integration_rule or "").strip()
        if not rule and not draft.match_keys:
            return None
        where = f"{table.layer}.{table.name}"
        if len(existing) + sum(1 for b in branches if not b.exists) < 2:
            notes.append(
                DraftNote(
                    "rule_needs_branches",
                    where,
                    "A table rule combines two or more branches; this table has one, so the "
                    "rule was left out.",
                )
            )
            return None
        if len(rule) > MAPPING_TEXT_MAX_LENGTH:
            problems.append(
                f"{where}: the integration rule is longer than {MAPPING_TEXT_MAX_LENGTH} "
                "characters."
            )
            return None
        try:
            keys = self._helpers._match_keys(db, table, list(draft.match_keys))
        except ApiError as exc:
            problems.append(f"{where}: {exc.message}")
            return None
        return {"integration_rule": rule or None, "match_keys": keys}

    def _branch(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        branch: DraftBranch,
        existing: MappingBranchRecord | None,
        problems: list[str],
        notes: list[DraftNote],
    ) -> PlannedBranch | None:
        where = f"{table.layer}.{table.name}: {branch.name}"
        try:
            if existing is not None:
                values = {f: getattr(existing, f) for f in _BRANCH_KEYS}
            else:
                values, parts = self._helpers._branch_values(
                    db,
                    warehouse,
                    table,
                    {
                        "name": branch.name,
                        "driving_input": branch.driving_input,
                        "joins": branch.joins,
                        "filters": branch.filters,
                        "group_by": branch.group_by,
                        "having": branch.having,
                    },
                )
                # Every column the joins, filters, GROUP BY and HAVING read must resolve in the
                # Layer below, as accepting the branch checks: an unqualified column (one in a
                # subquery, say) goes back to the model now, not to the member at accept.
                self._helpers._resolve(
                    db,
                    warehouse,
                    table,
                    ParsedExpression(value=(), uses=parts.refs, is_column=False),
                )
        except ApiError as exc:
            problems.append(f"{where}: {exc.message}")
            return None
        columns = {c.name.lower(): c for c in self._helpers._columns(db, table.id)}
        done: set[uuid.UUID] = set()
        out: list[dict[str, Any]] = []
        copies: dict[str, str] = {}  # a direct input (normalized) -> the column copying it
        if existing is not None:
            sent = {c.column.strip().lower() for c in branch.columns}
            by_id = {c.id: c.name for c in columns.values() if c.name.lower() not in sent}
            for column_id, sql in db.execute(
                sa.select(
                    ColumnMappingRecord.dw_column_id, ColumnMappingRecord.sql_expression
                ).where(
                    ColumnMappingRecord.branch_id == existing.id,
                    ColumnMappingRecord.mapping_type == "direct",
                )
            ):
                if column_id in by_id:
                    copies.setdefault("".join(sql.lower().split()), by_id[column_id])
        for draft in branch.columns:
            at = f"{where}.{draft.column}"
            column = columns.get(draft.column.strip().lower())
            if column is None:
                problems.append(f"{at}: the table has no such column.")
                continue
            if is_system_column(column):
                notes.append(
                    DraftNote("system_column", at, "DAWAM maps system columns itself; skipped.")
                )
                continue
            if column.id in done:
                problems.append(f"{at}: mapped twice in the branch.")
                continue
            done.add(column.id)
            entry = {
                "mapping_type": draft.mapping_type,
                "rule_text": draft.rule_text,
                "sql_expression": draft.sql_expression,
                "lookup": dict(draft.lookup) if draft.lookup else None,
            }
            try:
                derived = self._helpers.derive_mapping(db, warehouse, table, column, entry)
            except ApiError as exc:
                problems.append(f"{at}: {exc.message}")
                continue
            if derived.mapping_type == "direct" and derived.sql:
                other = copies.setdefault("".join(derived.sql.lower().split()), column.name)
                if other != column.name:
                    notes.append(
                        DraftNote(
                            "duplicate_input",
                            at,
                            f"{column.name} copies the same input as {other}; they may be "
                            "duplicates.",
                        )
                    )
            out.append(
                {
                    "column_id": str(column.id),
                    "column_name": column.name,
                    "mapping_type": derived.mapping_type,
                    "rule_text": derived.rule_text,
                    "sql_expression": derived.sql,
                    "lookup": derived.lookup,
                }
            )
        # The check validation makes of an aggregate table's branch: plain outputs the GROUP BY
        # covers. Run on the draft, so the model fixes it now, not the member after accepting.
        grouped = aggregate_errors(
            table.is_aggregate,
            warehouse.target_platform,
            SimpleNamespace(**{**values, "name": branch.name}),
            [
                (c["column_id"], c["column_name"], c["mapping_type"], c["sql_expression"])
                for c in out
            ],
        )
        if grouped:
            problems.extend(f"{where}: {e['message']}" for e in grouped)
            return None
        mapped = set(done)
        if existing is not None:  # what the branch already maps counts as mapped
            mapped |= set(
                db.scalars(
                    sa.select(ColumnMappingRecord.dw_column_id).where(
                        ColumnMappingRecord.branch_id == existing.id,
                        ColumnMappingRecord.mapping_type != "unmapped",
                    )
                )
            )
        left = [c.name for c in columns.values() if not is_system_column(c) and c.id not in mapped]
        if left and existing is not None:  # the model must finish a branch it started
            problems.append(
                f"{where}: leaves {', '.join(sorted(left))} unmapped; map them, or use "
                "not_in_branch if the branch can't supply them."
            )
            return None
        if left:  # a new branch may be completed later: a note, never a problem
            notes.append(
                DraftNote(
                    "unmapped_columns",
                    where,
                    "The draft leaves these columns unmapped: " + ", ".join(sorted(left)),
                )
            )
        return PlannedBranch(values, out, existing is not None)
