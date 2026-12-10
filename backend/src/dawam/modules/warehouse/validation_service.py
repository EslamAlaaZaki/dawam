"""Mapping validation, type warnings and coverage (spec §6.14, stories 104-106).

``run_validation`` reads every Core and Mart mapping of the Data Warehouse and returns the
problems an Editor must fix (``error``: SQL that does not parse, inputs outside the Layer
below, a non-aggregated output missing from the GROUP BY, and the impacts of a change no
propagation fixed: SQL naming a table or column that no longer exists, ``broken_reference``,
or one flagged ``source_removed``, ``removed_input``) or should look at (``warning``:
unmapped columns, a multi-branch table without an integration rule, and data-type
compatibility between a direct mapping's input and its target, see ``type_compat``).
Coverage is counted per table, per Layer and for the whole Data Warehouse, branch-aware as
``MappingService`` computes it; system columns and generated tables need no mapping and are
left out of the counts. Nothing is stored: both are computed on read.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.hooks import ModelingProgress

from .lineage_sql import ColumnRef, Unparsable, parse_branch, parse_expression
from .mapping_service import SOURCE_LAYER, SYSTEM_ROLES, MappingService, TableMappingView
from .source_changes import waiting_removals
from .tables import (
    DELETED,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    MappingBranchRecord,
    TableMappingRecord,
)
from .type_compat import check_types

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Problem:
    severity: Severity
    code: str
    message: str
    table_id: uuid.UUID
    table_name: str
    layer: str
    column_id: uuid.UUID | None = None
    column_name: str | None = None
    branch_id: uuid.UUID | None = None
    branch_name: str | None = None


@dataclass(frozen=True)
class Coverage:
    """Mappable columns (``total``) and how many are ``covered``; ``percent`` is 0-100.
    ``system`` counts the DAWAM-generated columns, which need no mapping and are not in
    ``total``."""

    total: int
    covered: int
    percent: int
    system: int = 0


@dataclass(frozen=True)
class TableCoverage:
    table_id: uuid.UUID
    table_name: str
    layer: str
    coverage: Coverage
    branch_count: int = 0


@dataclass(frozen=True)
class LayerCoverage:
    layer: str
    tables: list[TableCoverage]
    coverage: Coverage


@dataclass(frozen=True)
class CoverageReport:
    layers: list[LayerCoverage]
    coverage: Coverage


@dataclass(frozen=True)
class ValidationReport:
    problems: list[Problem]
    error_count: int
    warning_count: int
    coverage: CoverageReport


def _coverage(total: int, covered: int, system: int = 0) -> Coverage:
    return Coverage(total, covered, 100 * covered // total if total else 0, system)


class ValidationService:
    """Validation and coverage of a Workspace's mappings, for any member."""

    def __init__(
        self, engine: sa.Engine, *, workspaces: WorkspaceService, mappings: MappingService
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._mappings = mappings

    def run_validation(self, user: User, workspace_id: uuid.UUID) -> ValidationReport:
        """Problems of every Core and Mart mapping, errors first, with the coverage. 404
        ``not_set_up`` before the Data Warehouse exists."""
        views = self._views(user, workspace_id)
        problems = self._problems(workspace_id, views)
        problems.sort(key=lambda p: (p.severity != "error", p.layer, p.table_name))
        return ValidationReport(
            problems=problems,
            error_count=sum(p.severity == "error" for p in problems),
            warning_count=sum(p.severity == "warning" for p in problems),
            coverage=self._report(views),
        )

    def coverage(self, user: User, workspace_id: uuid.UUID) -> CoverageReport:
        """Mapping coverage per table, per Layer and for the Data Warehouse (any member)."""
        return self._report(self._views(user, workspace_id))

    def modeling_progress(self, workspace_id: uuid.UUID) -> list[ModelingProgress]:
        """DW Modeling progress per Layer, for the stage-progress port. Authorizes nothing:
        the stage-progress endpoint of ``workspaces`` has.

        Staging is generated, so it is complete once it has tables. A mapped Layer is
        ``complete`` when it has mappable columns, every one is covered and no saved mapping
        is unparsable or has errors, and ``in_progress`` once it has tables. It runs on every
        stage-progress read, so it is three plain queries: no SQL is composed or validated."""
        warehouse_id = (
            DataWarehouseRecord.workspace_id == workspace_id,
            DwTableRecord.data_warehouse_id == DataWarehouseRecord.id,
            DwTableRecord.status != DELETED,
        )
        with Session(self._engine) as db:
            columns = db.execute(
                sa.select(
                    DwTableRecord.layer,
                    DwTableRecord.id,
                    DwColumnRecord.id,
                    DwColumnRecord.is_system,
                    DwColumnRecord.role,
                    DwTableRecord.kind,
                )
                .select_from(DwTableRecord)
                .join(DataWarehouseRecord, sa.and_(*warehouse_id))
                .outerjoin(DwColumnRecord, DwColumnRecord.table_id == DwTableRecord.id)
            ).all()
            branches: dict[uuid.UUID, int] = {
                table_id: count
                for table_id, count in db.execute(
                    sa.select(TableMappingRecord.dw_table_id, sa.func.count(MappingBranchRecord.id))
                    .join(
                        MappingBranchRecord,
                        MappingBranchRecord.table_mapping_id == TableMappingRecord.id,
                    )
                    .group_by(TableMappingRecord.dw_table_id)
                    .join(DwTableRecord, DwTableRecord.id == TableMappingRecord.dw_table_id)
                    .join(DataWarehouseRecord, sa.and_(*warehouse_id))
                )
            }
            mapped = db.execute(
                sa.select(
                    ColumnMappingRecord.dw_column_id,
                    ColumnMappingRecord.branch_id,
                    ColumnMappingRecord.validation,
                    DwTableRecord.layer,
                )
                .join(DwColumnRecord, DwColumnRecord.id == ColumnMappingRecord.dw_column_id)
                .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
                .join(DataWarehouseRecord, sa.and_(*warehouse_id))
                .where(ColumnMappingRecord.mapping_type != "unmapped")
            ).all()
        done: dict[tuple[uuid.UUID, bool], int] = {}
        errored: set[str] = set()
        for column_id, branch_id, validation, layer in mapped:
            key = (column_id, branch_id is None)
            done[key] = done.get(key, 0) + 1
            if validation.get("unparsed") or validation.get("errors"):
                errored.add(layer)
        layers: dict[str, set[uuid.UUID]] = {}
        total: dict[str, int] = {}
        covered: dict[str, int] = {}
        for layer, table_id, column_id, is_system, role, kind in columns:
            layers.setdefault(layer, set()).add(table_id)
            if column_id is None or kind == "generated" or is_system or role in SYSTEM_ROLES:
                continue
            total[layer] = total.get(layer, 0) + 1
            # Branch-aware: every branch maps it (a table-level mapping when it has none).
            count = branches.get(table_id, 0)
            if (
                done.get((column_id, False), 0) >= count
                if count
                else done.get((column_id, True), 0) >= 1
            ):
                covered[layer] = covered.get(layer, 0) + 1
        result = [ModelingProgress("staging", "complete" if "staging" in layers else "not_started")]
        for layer in ("core", "mart"):
            if layer not in layers:
                status = "not_started"
            elif (
                total.get(layer, 0) > 0
                and covered.get(layer, 0) == total[layer]
                and layer not in errored
            ):
                status = "complete"
            else:
                status = "in_progress"
            result.append(ModelingProgress(layer, status))
        return result

    # -- internals ----------------------------------------------------------------------

    def _views(self, user: User, workspace_id: uuid.UUID) -> list[TableMappingView]:
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            exists = db.scalar(
                sa.select(DataWarehouseRecord.id).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            )
        if exists is None:
            raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
        return self._mappings.table_views(workspace_id)

    def _report(self, views: list[TableMappingView]) -> CoverageReport:
        layers: list[LayerCoverage] = []
        for layer in ("core", "mart"):
            tables = [
                TableCoverage(
                    v.table_id,
                    v.table_name,
                    v.layer,
                    _coverage(*self._count(v)),
                    len(v.branches),
                )
                for v in views
                if v.layer == layer and v.kind != "generated"
            ]
            layers.append(
                LayerCoverage(
                    layer,
                    tables,
                    _coverage(
                        sum(t.coverage.total for t in tables),
                        sum(t.coverage.covered for t in tables),
                        sum(t.coverage.system for t in tables),
                    ),
                )
            )
        return CoverageReport(
            layers,
            _coverage(
                sum(layer.coverage.total for layer in layers),
                sum(layer.coverage.covered for layer in layers),
                sum(layer.coverage.system for layer in layers),
            ),
        )

    @staticmethod
    def _count(view: TableMappingView) -> tuple[int, int, int]:
        mappable = [c for c in view.coverage if not c.system]
        system = len(view.coverage) - len(mappable)
        return len(mappable), sum(c.covered for c in mappable), system

    def _problems(self, workspace_id: uuid.UUID, views: list[TableMappingView]) -> list[Problem]:
        if not views:
            return []
        with Session(self._engine) as db:
            # Every column of the Workspace's Data Warehouse, by a join: an IN list with one
            # bind parameter per column would hit the database's parameter limit.
            columns = {
                c.id: c
                for c in db.scalars(
                    sa.select(DwColumnRecord)
                    .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
                    .join(
                        DataWarehouseRecord,
                        DataWarehouseRecord.id == DwTableRecord.data_warehouse_id,
                    )
                    .where(DataWarehouseRecord.workspace_id == workspace_id)
                )
            }
        problems: list[Problem] = []
        for view in views:
            if view.kind == "generated":
                continue
            problems.extend(self._table_problems(view, columns))
        problems.extend(self._impact_problems(workspace_id))
        return problems

    def _impact_problems(self, workspace_id: uuid.UUID) -> list[Problem]:
        """What a rename, a delete or a removal from the source (its Removed row waiting in
        Source changes) left behind in the mappings: the SQL
        text is the master, so it is read again against the Layer below as it is now."""
        with Session(self._engine) as db:
            warehouse = db.scalars(
                sa.select(DataWarehouseRecord).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            ).first()
            if warehouse is None:
                return []
            removals = waiting_removals(db, warehouse.id)
            tables: dict[tuple[str, str], tuple[str, uuid.UUID]] = {}
            columns: dict[tuple[str, str, str], str] = {}
            for table, column in db.execute(
                sa.select(DwTableRecord, DwColumnRecord)
                .outerjoin(DwColumnRecord, DwColumnRecord.table_id == DwTableRecord.id)
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.status != DELETED,
                )
            ):
                table_status = "source_removed" if table.id in removals else "present"
                tables[(table.layer, table.name.lower())] = (table_status, table.id)
                if column is not None:
                    removed = table.id in removals or column.id in removals
                    columns[(table.layer, table.name.lower(), column.name.lower())] = (
                        "source_removed" if removed else "present"
                    )
            mappings = db.execute(
                sa.select(ColumnMappingRecord, DwColumnRecord, DwTableRecord, MappingBranchRecord)
                .join(DwColumnRecord, DwColumnRecord.id == ColumnMappingRecord.dw_column_id)
                .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
                .outerjoin(
                    MappingBranchRecord, MappingBranchRecord.id == ColumnMappingRecord.branch_id
                )
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer.in_(("core", "mart")),
                    DwTableRecord.status != DELETED,
                    DwTableRecord.kind != "generated",
                    ColumnMappingRecord.mapping_type != "unmapped",
                )
                .order_by(DwTableRecord.name, DwColumnRecord.ordinal)
            ).all()
            branches = db.execute(
                sa.select(MappingBranchRecord, DwTableRecord)
                .join(
                    TableMappingRecord,
                    TableMappingRecord.id == MappingBranchRecord.table_mapping_id,
                )
                .join(DwTableRecord, DwTableRecord.id == TableMappingRecord.dw_table_id)
                .where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer.in_(("core", "mart")),
                    DwTableRecord.status != DELETED,
                )
                .order_by(DwTableRecord.name, MappingBranchRecord.ordinal)
            ).all()
        platform = warehouse.target_platform

        def check(refs, below: str) -> list[tuple[str, str]]:
            found: list[tuple[str, str]] = []
            for ref in refs:
                if ref.table is None:
                    continue
                status = columns.get((below, ref.table, ref.column))
                name = f"{ref.table}.{ref.column}"
                if status is None:
                    found.append(
                        ("broken_reference", f"Reads {name}, which no longer exists in {below}.")
                    )
                elif status == "source_removed":
                    found.append(
                        ("removed_input", f"Reads {name}, which was removed from the source.")
                    )
            return found

        problems: list[Problem] = []
        for record, column, table, branch in mappings:
            if record.validation.get("unparsed") or record.validation.get("errors"):
                continue  # already reported with the mapping
            below = SOURCE_LAYER[table.layer]
            refs: list[ColumnRef] = []
            texts = [record.sql_expression] if record.sql_expression else []
            texts += _lookup_texts(record.lookup)
            for text in texts:
                try:
                    parsed = parse_expression(text, platform)
                except Unparsable:
                    continue
                refs += [*parsed.value, *parsed.uses]
            for code, message in dict.fromkeys(check(refs, below)):
                problems.append(
                    Problem(
                        "error",
                        code,
                        f"{column.name}: {message}",
                        table.id,
                        table.name,
                        table.layer,
                        column_id=column.id,
                        column_name=column.name,
                        branch_id=branch.id if branch else None,
                        branch_name=branch.name if branch else None,
                    )
                )
        for branch, table in branches:
            below = SOURCE_LAYER[table.layer]
            try:
                parts = parse_branch(
                    branch.driving_input,
                    branch.joins,
                    branch.filters,
                    branch.group_by,
                    branch.having,
                    platform,
                )
            except Unparsable:
                continue
            found = [
                ("broken_reference", f"Reads {name}, which no longer exists in {below}.")
                for name in parts.tables
                if (below, name) not in tables
            ]
            found += [
                ("removed_input", f"Reads {name}, which was removed from the source.")
                for name in parts.tables
                if tables.get((below, name), ("present",))[0] == "source_removed"
            ]
            known = {name for name in parts.tables if (below, name) in tables}
            found += check([r for r in parts.refs if r.table in known], below)
            for code, message in dict.fromkeys(found):
                problems.append(
                    Problem(
                        "error",
                        code,
                        message,
                        table.id,
                        table.name,
                        table.layer,
                        branch_id=branch.id,
                        branch_name=branch.name,
                    )
                )
        return problems

    @staticmethod
    def _table_problems(
        view: TableMappingView, columns: dict[uuid.UUID, DwColumnRecord]
    ) -> list[Problem]:
        def problem(severity: Severity, code: str, message: str, **where) -> Problem:
            return Problem(
                severity, code, message, view.table_id, view.table_name, view.layer, **where
            )

        found: list[Problem] = []
        branch_names = {b.id: b.name for b in view.branches}
        for branch in view.branches:
            for error in branch.errors:
                found.append(
                    problem(
                        "error",
                        error["code"],
                        error["message"],
                        column_id=error.get("column_id"),
                        column_name=error.get("column_name"),
                        branch_id=branch.id,
                        branch_name=branch.name,
                    )
                )
        groups = (
            [(None, view.columns)] if not view.branches else [(b, b.columns) for b in view.branches]
        )
        for branch, mapped in groups:
            where = {"branch_id": branch.id, "branch_name": branch.name} if branch else {}
            for column in mapped:
                at = {"column_id": column.column_id, "column_name": column.column_name} | where
                if column.validation.get("unparsed"):
                    found.append(
                        problem(
                            "error",
                            "unparsed_sql",
                            _first_message(column) or "Unparsable SQL.",
                            **at,
                        )
                    )
                else:
                    found.extend(
                        problem("error", e.get("code", "invalid_mapping"), e["message"], **at)
                        for e in column.validation.get("errors", [])
                    )
                found.extend(_type_problems(problem, column, columns, at))
        for covered in view.coverage:
            if covered.covered or covered.system:
                continue
            names = [branch_names[b] for b in covered.missing_branch_ids if b in branch_names]
            detail = f" in {', '.join(names)}" if names else ""
            found.append(
                problem(
                    "warning",
                    "unmapped_column",
                    f"{covered.column_name} is not mapped{detail}.",
                    column_id=covered.column_id,
                    column_name=covered.column_name,
                )
            )
        if len(view.branches) > 1 and not (view.integration_rule or "").strip():
            found.append(
                problem(
                    "warning",
                    "missing_integration_rule",
                    f"{view.table_name} is fed by {len(view.branches)} branches but has no "
                    "integration rule (deduplication, survivorship).",
                )
            )
        return found


def _lookup_texts(lookup) -> list[str]:
    if not lookup:
        return []
    texts = [t for t in lookup.get("nk_inputs") or [] if isinstance(t, str)]
    if isinstance(lookup.get("as_of_input"), str):
        texts.append(lookup["as_of_input"])
    return texts


def _first_message(column) -> str:
    errors = column.validation.get("errors", [])
    return errors[0]["message"] if errors else ""


def _mapped_columns(view: TableMappingView):
    if view.branches:
        for branch in view.branches:
            yield from branch.columns
    else:
        yield from view.columns


def _type_problems(problem, column, columns: dict[uuid.UUID, DwColumnRecord], at) -> list[Problem]:
    """Type warnings for a direct mapping of exactly one column."""
    if column.mapping_type != "direct" or len(column.inputs) != 1:
        return []
    source, target = columns.get(column.inputs[0].column_id), columns.get(column.column_id)
    if source is None or target is None:
        return []
    return [
        problem("warning", w.code, f"{column.column_name}: {w.message}", **at)
        for w in check_types(
            source.data_type, target.data_type, source.is_nullable, target.is_nullable
        )
    ]
