"""Direct-apply downstream changes (spec §6.10, stories 53, 113, 113a).

A structural change to a Staging, Core or Mart table or column is applied, and what it
reaches in the Layers above is applied with it, at once: nothing is proposed and nothing
waits for review. ``plan_downstream`` says what a change (or several, in one pass) does to
Core and Mart; ``apply_downstream`` applies that plan in the caller's transaction. The rule
table (a **direct** copy is a column mapped ``direct``, followed up the chain; **derived** is
any other mapping, or a table's join, filter, GROUP BY or HAVING):

- **Rename**: direct copies with the same name are renamed (and their readers follow); the
  name is rewritten in every derived mapping, lookup and branch that names it.
- **Type change**: direct copies are retyped, up the chain; derived columns are kept as they
  are and listed as ``needs_review`` (a sentence, nothing stored on the column).
- **Now nullable**: direct copies are made nullable, up the chain (a key is listed as
  ``needs_review`` instead); keys and NOT NULL columns fed through derived mappings are
  listed as ``needs_review``. **Now NOT NULL** changes nothing.
- **Removed** (deleted, or removed from the source and accepted in Source changes): derived
  columns that read it are unmapped, and tables whose join, filter or driving input reads it
  lose that branch (unmapped). Direct copies keep their column and lose their mapping, or,
  when the caller asks (``delete_direct_copies``, a source removal), are deleted and removed
  in turn.
- **Mapped** (a Mart column newly mapped ``direct`` from Core): KPIs linked to the Core column
  are re-pointed (the kpis module does it from ``repoints``).

Readers are found through the stored lineage edges (``value`` and ``uses`` edges with their
mapping or branch), and only those mappings and branches are parsed, so a change costs what
it reaches, not the size of the Layer above. KPIs are another module's: the plan carries what
they need (renames to respell in formula SQL, removed names and the columns whose KPIs become
Not linked, re-pointings), and the propagation module puts the two together behind the
``Downstream`` port the editors call. Everything runs in the caller's session and authorizes
nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.platform.errors import ApiError

from . import audit_names
from .lineage_sql import BRANCH_PARTS, Renames, branch_reads, rename_in_branch, rename_in_expression
from .schema_reader import SchemaColumn, describe_columns
from .tables import (
    DELETED,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    LineageEdgeRecord,
    MappingBranchRecord,
    TableMappingRecord,
)

StructuralKind = Literal["rename", "retype", "nullability", "removed", "mapped"]
Action = Literal[
    "add",
    "rename",
    "retype",
    "make_nullable",
    "make_not_null",
    "rewrite",
    "unmap",
    "delete",
    "needs_review",
    "not_linked",
    "repoint",
]

UPPER = {"staging": "core", "core": "mart"}
"""The Layer mapped from a Layer."""
LAYERS = ("staging", "core", "mart", "kpi")
"""How items are ordered and grouped, upstream first."""
KEY_ROLES = ("sk", "nk", "fk")
COLUMN_ACTIONS = ("rename", "retype", "make_nullable", "delete")
"""Applied before the mapping changes of the same Layer, which may read their new names."""


@dataclass(frozen=True)
class StructuralChange:
    """A structural change made to a DW table or column (applied, or about to be).

    ``rename``: ``old``/``new`` names. ``retype``: ``old``/``new`` neutral types.
    ``nullability``: ``old``/``new`` ``is_nullable``. ``removed``: deleted (or about to
    be). ``mapped``: a Mart column's mapping was saved (KPIs linked to the
    Core column it reads may be re-pointed). A deleted object may no longer exist, so its
    ``layer``, ``table_name`` and ``column_name`` (``None`` for a table) are given."""

    object_type: Literal["dw_table", "dw_column"]
    object_id: uuid.UUID
    kind: StructuralKind
    old: Any = None
    new: Any = None
    layer: str = ""
    table_name: str = ""
    column_name: str | None = None


@dataclass
class DownstreamItem:
    """One thing a change does above it, as the delete confirm and the Source changes
    impact view list it."""

    layer: str
    """``staging``, ``core``, ``mart`` or ``kpi``."""
    action: Action
    object_type: str
    """``dw_column``, ``dw_table`` or ``kpi``."""
    object_id: uuid.UUID
    label: str
    """``layer.table.column``, ``layer.table`` or the KPI's name."""
    reason: str
    values: dict[str, Any] = field(default_factory=dict)
    """What applying it sets (the mapping or branch id and its new text, a type)."""


@dataclass
class DownstreamPlan:
    items: list[DownstreamItem] = field(default_factory=list)
    """Upstream first; within a Layer, column changes before mapping changes."""
    kpi_renames: list[Renames] = field(default_factory=list)
    """Names KPI formula SQL must respell (each for one Core or Mart schema)."""
    kpi_removals: list[Renames] = field(default_factory=list)
    """Removed Core and Mart names, and those of ``unlinked_columns``: a KPI whose formula
    names one becomes Not linked."""
    unlinked_columns: set[uuid.UUID] = field(default_factory=set)
    """Columns a removal takes away or unmaps, and everything downstream of them: KPIs linked
    to one become Not linked."""
    repoints: list[tuple[SchemaColumn, SchemaColumn]] = field(default_factory=list)
    """(Core column, the Mart column now mapped ``direct`` from it)."""
    layer_schemas: dict[str, str] = field(default_factory=dict)
    platform: str = ""


class Downstream(Protocol):
    """What a change does downstream, in every Layer and the KPIs. The ``propagation``
    module imports this one, so the editors reach it through this port, which the
    composition root fills. Both run in the caller's transaction."""

    def plan(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        changes: Sequence[StructuralChange],
        *,
        delete_direct_copies: bool = False,
    ) -> DownstreamPlan: ...

    def plan_each(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        changes: Sequence[Sequence[StructuralChange]],
        *,
        delete_direct_copies: bool = False,
    ) -> list[DownstreamPlan]:
        """One plan per entry of ``changes``, each the plan ``plan`` makes for that entry
        alone."""
        ...

    def apply(
        self,
        db: Session,
        user: User,
        workspace_id: uuid.UUID,
        changes: Sequence[StructuralChange],
        *,
        at: datetime,
        delete_direct_copies: bool = False,
    ) -> DownstreamPlan: ...


def same_type(a: Any, b: Any) -> bool:
    """Whether two neutral types are the same, however many of their keys are spelled out."""
    keys = ("type", "length", "precision", "scale")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return a == b
    return all(a.get(k) == b.get(k) for k in keys)


def type_label(data_type: Any) -> str:
    if not isinstance(data_type, dict):
        return str(data_type)
    kind = data_type.get("type", "?")
    if data_type.get("length"):
        return f"{kind}({data_type['length']})"
    if data_type.get("precision") is not None:
        return f"{kind}({data_type['precision']},{data_type.get('scale') or 0})"
    return str(kind)


def _column_label(table: DwTableRecord, column: DwColumnRecord) -> str:
    return f"{table.layer}.{table.name}.{column.name}"


def _table_label(table: DwTableRecord) -> str:
    return f"{table.layer}.{table.name}"


@dataclass
class _Reader:
    """A mapping that reads a changed column, as it will be once the plan is applied."""

    record: ColumnMappingRecord
    column: DwColumnRecord
    table: DwTableRecord
    sql: str
    lookup: dict[str, Any] | None
    item: DownstreamItem | None = None


@dataclass
class _Branch:
    record: MappingBranchRecord
    table: DwTableRecord
    parts: dict[str, str | None]
    item: DownstreamItem | None = None


IN_CHUNK = 5000
"""Ids per ``IN`` list: any number of them stays under the driver's bind parameter limit."""


def _in_chunks(db: Session, ids: list[uuid.UUID], query: Any) -> Iterable[Any]:
    """The rows of ``query(chunk)`` for every chunk of ``ids``."""
    for start in range(0, len(ids), IN_CHUNK):
        yield from db.execute(query(ids[start : start + IN_CHUNK]))


_Edge = tuple[str, uuid.UUID | None, uuid.UUID | None, str, uuid.UUID]
"""(kind, mapping id, branch id, to type, to id) of a lineage edge."""


class PlanReads:
    """What planning reads of the model, loaded in batches and kept: one plan's, or those
    of several plans made one by one (``plan_each_downstream``), which then cost one load."""

    def __init__(self, db: Session, warehouse: DataWarehouseRecord) -> None:
        self.db = db
        self.warehouse = warehouse
        self.columns: dict[uuid.UUID, tuple[DwColumnRecord, DwTableRecord] | None] = {}
        self.tables: dict[uuid.UUID, DwTableRecord | None] = {}
        self.table_columns: dict[uuid.UUID, list[uuid.UUID]] = {}
        self.edges: dict[uuid.UUID, list[_Edge]] = {}
        self.mappings: dict[
            uuid.UUID, tuple[ColumnMappingRecord, DwColumnRecord, DwTableRecord] | None
        ] = {}
        self.branches: dict[uuid.UUID, tuple[MappingBranchRecord, DwTableRecord] | None] = {}

    def load_columns(self, ids: Iterable[uuid.UUID]) -> None:
        missing = list({i for i in ids if i not in self.columns})
        if not missing:
            return
        self.columns.update(dict.fromkeys(missing))
        for column, table in _in_chunks(
            self.db,
            missing,
            lambda chunk: (
                sa.select(DwColumnRecord, DwTableRecord)
                .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
                .where(
                    DwColumnRecord.id.in_(chunk),
                    DwTableRecord.data_warehouse_id == self.warehouse.id,
                )
            ),
        ):
            self.columns[column.id] = (column, table)
            self.tables[table.id] = table

    def column(self, column_id: uuid.UUID) -> tuple[DwColumnRecord, DwTableRecord] | None:
        self.load_columns([column_id])
        return self.columns[column_id]

    def table(self, table_id: uuid.UUID) -> DwTableRecord | None:
        if table_id not in self.tables:
            self.tables[table_id] = self.db.scalars(
                sa.select(DwTableRecord).where(
                    DwTableRecord.id == table_id,
                    DwTableRecord.data_warehouse_id == self.warehouse.id,
                )
            ).first()
        return self.tables[table_id]

    def columns_of(self, table_id: uuid.UUID) -> list[uuid.UUID]:
        if table_id not in self.table_columns:
            self.table_columns[table_id] = list(
                self.db.scalars(
                    sa.select(DwColumnRecord.id).where(DwColumnRecord.table_id == table_id)
                )
            )
        return self.table_columns[table_id]

    def edges_from(self, ids: Iterable[uuid.UUID]) -> list[_Edge]:
        """The lineage edges from ``ids`` (every kind), in the order they were loaded."""
        ids = list(dict.fromkeys(ids))
        missing = [i for i in ids if i not in self.edges]
        if missing:
            for i in missing:
                self.edges[i] = []
            for from_id, *edge in _in_chunks(
                self.db,
                missing,
                lambda chunk: sa.select(
                    LineageEdgeRecord.from_id,
                    LineageEdgeRecord.kind,
                    LineageEdgeRecord.mapping_id,
                    LineageEdgeRecord.branch_id,
                    LineageEdgeRecord.to_type,
                    LineageEdgeRecord.to_id,
                ).where(LineageEdgeRecord.from_id.in_(chunk)),
            ):
                self.edges[from_id].append(tuple(edge))  # type: ignore[arg-type]
        return [e for i in ids for e in self.edges[i]]

    def load_mappings(self, ids: Iterable[uuid.UUID]) -> None:
        missing = list({i for i in ids if i not in self.mappings})
        if not missing:
            return
        self.mappings.update(dict.fromkeys(missing))
        for record, column, table in _in_chunks(
            self.db,
            missing,
            lambda chunk: (
                sa.select(ColumnMappingRecord, DwColumnRecord, DwTableRecord)
                .join(DwColumnRecord, DwColumnRecord.id == ColumnMappingRecord.dw_column_id)
                .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
                .where(ColumnMappingRecord.id.in_(chunk), DwTableRecord.status != DELETED)
            ),
        ):
            self.mappings[record.id] = (record, column, table)
            self.columns.setdefault(column.id, (column, table))
            self.tables.setdefault(table.id, table)

    def load_branches(self, ids: Iterable[uuid.UUID]) -> None:
        missing = list({i for i in ids if i not in self.branches})
        if not missing:
            return
        self.branches.update(dict.fromkeys(missing))
        for branch, table in _in_chunks(
            self.db,
            missing,
            lambda chunk: (
                sa.select(MappingBranchRecord, DwTableRecord)
                .join(
                    TableMappingRecord,
                    TableMappingRecord.id == MappingBranchRecord.table_mapping_id,
                )
                .join(DwTableRecord, DwTableRecord.id == TableMappingRecord.dw_table_id)
                .where(MappingBranchRecord.id.in_(chunk), DwTableRecord.status != DELETED)
            ),
        ):
            self.branches[branch.id] = (branch, table)

    def warm(self, column_ids: Iterable[uuid.UUID]) -> None:
        """Load, a Layer at a time, what planning from ``column_ids`` may read: the columns,
        the edges from them and from everything they feed, and the mappings and branches
        those edges belong to (a few queries for any number of plans)."""
        frontier = set(column_ids)
        seen: set[uuid.UUID] = set()
        while frontier:
            self.load_columns(frontier)
            seen |= frontier
            # Planning never follows a lookup edge (``reading``, ``downstream_of``).
            edges = [e for e in self.edges_from(frontier) if e[0] != "lookup"]
            mapping_ids = {m for _, m, _, _, _ in edges if m is not None}
            self.load_mappings(mapping_ids)
            self.load_branches(b for _, _, b, _, _ in edges if b is not None)
            self.load_branches(
                found[0].branch_id
                for m in mapping_ids
                if (found := self.mappings[m]) is not None and found[0].branch_id is not None
            )
            frontier = {t for _, _, _, to_type, t in edges if to_type == "dw_column"} - seen


class _Planner:
    def __init__(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        *,
        delete_direct_copies: bool,
        reads: PlanReads | None = None,
    ) -> None:
        self.db = db
        self.warehouse = warehouse
        self.reads = reads or PlanReads(db, warehouse)
        self.platform = warehouse.target_platform
        self.schemas = dict(warehouse.layer_physical_schemas)
        self.delete_direct_copies = delete_direct_copies
        self.out = DownstreamPlan(layer_schemas=self.schemas, platform=self.platform)
        self.columns: dict[tuple[str, uuid.UUID], DownstreamItem] = {}
        self.readers: dict[uuid.UUID, _Reader] = {}
        self.branches: dict[uuid.UUID, _Branch] = {}
        self.dropped_branches: set[uuid.UUID] = set()
        self.removed_ids: set[uuid.UUID] = set()
        self.followed: set[tuple[str, uuid.UUID]] = set()
        """Direct copies a retype or nullability change was followed through (no loop)."""
        self.unlinked: set[uuid.UUID] = set()

    # -- reading ----------------------------------------------------------------------

    def column(self, column_id: uuid.UUID) -> tuple[DwColumnRecord, DwTableRecord] | None:
        return self.reads.column(column_id)

    def table(self, table_id: uuid.UUID) -> DwTableRecord | None:
        return self.reads.table(table_id)

    def table_columns(self, table_id: uuid.UUID) -> list[uuid.UUID]:
        return self.reads.columns_of(table_id)

    def reading(
        self, column_ids: Sequence[uuid.UUID]
    ) -> tuple[list[tuple[_Reader, str]], list[_Branch]]:
        """The mappings (with the kind of edge they read through) and the branches that read
        any of ``column_ids``, from the lineage edges; only those are loaded."""
        if not column_ids:
            return [], []
        kinds: dict[uuid.UUID, str] = {}
        branch_ids: dict[uuid.UUID, None] = {}
        for kind, mapping_id, branch_id, _, _ in self.reads.edges_from(column_ids):
            if kind not in ("value", "uses"):
                continue
            if mapping_id is not None and kinds.get(mapping_id) != "value":
                kinds[mapping_id] = kind
            if branch_id is not None:
                branch_ids[branch_id] = None
        self.reads.load_mappings(kinds)
        new = [
            found
            for m in kinds
            if m not in self.readers and (found := self.reads.mappings[m]) is not None
        ]
        # In the order the plan lists them (by table, then column).
        new.sort(key=lambda f: (f[2].name, f[1].ordinal, str(f[0].id)))
        for record, column, table in new:
            self.readers[record.id] = _Reader(
                record, column, table, record.sql_expression or "", record.lookup
            )
        readers = [(self.readers[m], kind) for m, kind in kinds.items() if m in self.readers]
        readers.sort(key=lambda r: (r[0].table.name, r[0].column.ordinal, str(r[0].record.id)))
        for reader, _ in readers:
            if reader.record.branch_id is not None:
                branch_ids.setdefault(reader.record.branch_id, None)
        return readers, self.load_branches(list(branch_ids))

    def load_branches(self, ids: list[uuid.UUID]) -> list[_Branch]:
        self.reads.load_branches(ids)
        for branch_id in ids:
            found = self.reads.branches[branch_id]
            if found is not None and branch_id not in self.branches:
                branch, table = found
                parts = {part: getattr(branch, part) for part in BRANCH_PARTS}
                self.branches[branch_id] = _Branch(branch, table, parts)
        found = [self.branches[b] for b in ids if b in self.branches]
        return sorted(found, key=lambda b: (b.table.name, b.record.ordinal))

    def with_naming(self, branches: list[_Branch], layer: str, table_name: str) -> list[_Branch]:
        """``branches`` and the branches of the Layer above whose text names ``table_name``
        (a branch reading only its driving input has no edge from it); only those are
        parsed."""
        upper = UPPER.get(layer)
        if upper is None or not table_name:
            return branches
        needle = table_name.lower()
        ids = self.db.scalars(
            sa.select(MappingBranchRecord.id)
            .join(TableMappingRecord, TableMappingRecord.id == MappingBranchRecord.table_mapping_id)
            .join(DwTableRecord, DwTableRecord.id == TableMappingRecord.dw_table_id)
            .where(
                DwTableRecord.data_warehouse_id == self.warehouse.id,
                DwTableRecord.layer == upper,
                DwTableRecord.status != DELETED,
                sa.or_(
                    *(
                        sa.func.lower(getattr(MappingBranchRecord, part)).contains(needle)
                        for part in BRANCH_PARTS
                    )
                ),
            )
        )
        known = {b.record.id for b in branches}
        return branches + [b for b in self.load_branches(list(ids)) if b.record.id not in known]

    def fed(self, column_id: uuid.UUID) -> list[tuple[_Reader, str]]:
        """The mappings ``column_id`` feeds a value to."""
        readers, _ = self.reading([column_id])
        return [(r, kind) for r, kind in readers if kind == "value"]

    # -- planning ---------------------------------------------------------------------

    def run(self, changes: Sequence[StructuralChange]) -> DownstreamPlan:
        queue = list(changes)
        while queue:
            change = queue.pop(0)
            if change.kind == "rename":
                queue.extend(self.renamed(change))
            elif change.kind == "retype":
                queue.extend(self.retyped(change))
            elif change.kind == "nullability":
                queue.extend(self.nullable(change))
            elif change.kind == "removed":
                queue.extend(self.removed(change))
            elif change.kind == "mapped":
                self.mapped(change)
        return self.finish()

    def renamed(self, change: StructuralChange) -> list[StructuralChange]:
        if change.object_type == "dw_table":
            table = self.table(change.object_id)
            if table is None:
                return []
            # Only this Layer's table: a same-named one in another Layer's schema is not it.
            names = self.with_schema(
                Renames(tables={str(change.old).lower(): str(change.new)}, columns={}),
                table.layer,
            )
            readers, branches = self.reading(self.table_columns(table.id))
            branches = self.with_naming(branches, table.layer, str(change.old))
        else:
            found = self.column(change.object_id)
            if found is None:
                return []
            table = found[1]
            names = Renames(
                tables={}, columns={(table.name.lower(), str(change.old).lower()): str(change.new)}
            )
            readers, branches = self.reading([change.object_id])
        if table.layer in ("core", "mart"):
            self.out.kpi_renames.append(self.with_schema(names, table.layer))
        for reader, _ in readers:
            self.rewrite(reader, names)
        for branch in branches:
            self.rewrite_branch(branch, names)
        if change.object_type != "dw_column":
            return []
        follow: list[StructuralChange] = []
        old = str(change.old).lower()
        for reader, _ in readers:
            copy, down_table = reader.column, reader.table
            if reader.record.mapping_type != "direct" or copy.name.lower() != old:
                continue
            if down_table.layer != UPPER.get(table.layer) or ("rename", copy.id) in self.columns:
                continue
            if self.name_taken(down_table.id, str(change.new), copy.id):
                continue
            self.add_column(
                "rename",
                down_table,
                copy,
                f"direct copy: renamed to {change.new}",
                {"name": str(change.new)},
            )
            follow.append(StructuralChange("dw_column", copy.id, "rename", copy.name, change.new))
        return follow

    def retyped(self, change: StructuralChange) -> list[StructuralChange]:
        if change.object_type != "dw_column":
            return []
        found = self.column(change.object_id)
        if found is None:
            return []
        follow: list[StructuralChange] = []
        for reader, _ in self.fed(change.object_id):
            copy, down_table = reader.column, reader.table
            direct = reader.record.mapping_type == "direct"
            if not direct or down_table.layer != UPPER.get(found[1].layer):
                source = found[0]
                self.needs_review(
                    down_table,
                    copy,
                    f"Kept as it is. Its mapping reads `{source.name}`, which becomes "
                    f"{type_label(change.new)}; check whether `{copy.name}`'s type should "
                    "change too.",
                )
                continue
            if ("retype", copy.id) in self.followed:
                continue
            self.followed.add(("retype", copy.id))
            if not same_type(copy.data_type, change.new):
                self.add_column(
                    "retype",
                    down_table,
                    copy,
                    f"direct copy: retyped to {type_label(change.new)}",
                    {"data_type": change.new},
                )
            # Followed through a copy that already has the type: one above may not.
            follow.append(
                StructuralChange("dw_column", copy.id, "retype", copy.data_type, change.new)
            )
        return follow

    def nullable(self, change: StructuralChange) -> list[StructuralChange]:
        if change.object_type != "dw_column" or not change.new or change.old:
            return []  # only a column that became nullable can break what it feeds
        found = self.column(change.object_id)
        if found is None:
            return []
        follow: list[StructuralChange] = []
        for reader, _ in self.fed(change.object_id):
            copy, down_table = reader.column, reader.table
            direct = reader.record.mapping_type == "direct"
            if (
                direct
                and down_table.layer == UPPER.get(found[1].layer)
                and copy.role not in KEY_ROLES
            ):
                if ("make_nullable", copy.id) in self.followed:
                    continue
                self.followed.add(("make_nullable", copy.id))
                if not copy.is_nullable:
                    self.add_column(
                        "make_nullable",
                        down_table,
                        copy,
                        "direct copy: made nullable",
                        {"is_nullable": True},
                    )
                # Followed through a copy already nullable: one above may not be.
                follow.append(StructuralChange("dw_column", copy.id, "nullability", False, True))
            elif not copy.is_nullable or copy.role in KEY_ROLES:
                source = found[0]
                kept = "NOT NULL" if not copy.is_nullable else "as a key"
                self.needs_review(
                    down_table,
                    copy,
                    f"Kept {kept}. Its mapping reads `{source.name}`, which can now be null; "
                    "check the mapping or allow nulls.",
                )
        return follow

    def removed(self, change: StructuralChange) -> list[StructuralChange]:
        layer, table_name, column_name = change.layer, change.table_name, change.column_name
        if change.object_type == "dw_table":
            table = self.table(change.object_id)
            if table is not None:
                layer, table_name = table.layer, table.name
            ids = self.table_columns(change.object_id)
            names = self.with_schema(
                Renames(tables={table_name.lower(): table_name}, columns={}), layer
            )
        else:
            found = self.column(change.object_id)
            if found is not None:
                layer, table_name, column_name = found[1].layer, found[1].name, found[0].name
            ids = [change.object_id]
            key = (table_name.lower(), str(column_name).lower())
            names = Renames(tables={}, columns={key: str(column_name)})
        self.removed_ids.update([change.object_id, *ids])
        self.unlinked.update([change.object_id, *ids])
        if layer in ("core", "mart"):
            self.out.kpi_removals.append(self.with_schema(names, layer))
        readers, branches = self.reading(ids)
        if change.object_type == "dw_table":
            branches = self.with_naming(branches, layer, table_name)
        for branch in branches:
            reason = self.branch_reason(branch, names)
            if reason is not None:
                self.drop_branch(branch, reason)
        follow: list[StructuralChange] = []
        for reader, kind in readers:
            record, copy, down_table = reader.record, reader.column, reader.table
            if copy.id in self.removed_ids or record.mapping_type == "unmapped":
                continue
            direct = record.mapping_type == "direct" and kind == "value"
            # A source table removal deletes direct copies even in a branch it unmaps (a
            # table mapped FROM the removed one stays, unmapped, without them).
            in_table_removal = change.object_type == "dw_table" and self.delete_direct_copies
            if record.branch_id in self.dropped_branches and not (direct and in_table_removal):
                continue
            if direct:
                if self.delete_direct_copies:
                    self.add_column("delete", down_table, copy, "direct copy: deleted", {})
                    follow.append(
                        StructuralChange(
                            "dw_column",
                            copy.id,
                            "removed",
                            layer=down_table.layer,
                            table_name=down_table.name,
                            column_name=copy.name,
                        )
                    )
                    continue
                reason = "direct copy: kept, mapping removed"
            elif record.mapping_type == "lookup":
                reason = "lookup reads it; mapping removed"
            else:
                reason = "its expression reads it; mapping removed"
            self.unmap(reader, reason)
        return follow

    def mapped(self, change: StructuralChange) -> None:
        found = self.column(change.object_id)
        if found is None or found[1].layer != "mart":
            return
        rows = self.db.execute(
            sa.select(LineageEdgeRecord.from_id)
            .join(ColumnMappingRecord, ColumnMappingRecord.id == LineageEdgeRecord.mapping_id)
            .where(
                LineageEdgeRecord.kind == "value",
                LineageEdgeRecord.to_id == found[0].id,
                ColumnMappingRecord.mapping_type == "direct",
            )
        )
        sources = list(dict.fromkeys(rows.scalars()))
        described = {
            c.id: c
            for c in describe_columns(self.db, self.warehouse.workspace_id, [*sources, found[0].id])
        }
        mart = described.get(found[0].id)
        for source in sources:
            core = described.get(source)
            if core is not None and core.layer == "core" and mart is not None:
                self.out.repoints.append((core, mart))

    # -- items ------------------------------------------------------------------------

    def add_column(
        self,
        action: Action,
        table: DwTableRecord,
        column: DwColumnRecord,
        reason: str,
        values: dict[str, Any],
    ) -> None:
        self.columns[(action, column.id)] = DownstreamItem(
            table.layer,
            action,
            "dw_column",
            column.id,
            _column_label(table, column),
            reason,
            {"table_id": table.id, **values},
        )
        if action == "delete":
            self.removed_ids.add(column.id)
            self.unlinked.add(column.id)

    def needs_review(self, table: DwTableRecord, column: DwColumnRecord, reason: str) -> None:
        """List a column that is kept as it is but may need a look; nothing is stored."""
        if ("needs_review", column.id) in self.columns:
            return
        self.add_column("needs_review", table, column, reason, {})

    def rewrite(self, reader: _Reader, names: Renames) -> None:
        if reader.item is not None and reader.item.action == "unmap":
            return
        sql = rename_in_expression(reader.sql, self.platform, names) if reader.sql else ""
        lookup = _rename_lookup(reader.lookup, self.platform, names) if reader.lookup else None
        if sql == reader.sql and lookup == reader.lookup:
            return
        reader.sql, reader.lookup = sql, lookup
        if reader.item is None:
            reader.item = DownstreamItem(
                reader.table.layer,
                "rewrite",
                "dw_column",
                reader.column.id,
                _column_label(reader.table, reader.column),
                "its mapping names it; rewritten",
            )
        reader.item.values = {
            "mapping_id": reader.record.id,
            "sql_expression": sql,
            "lookup": lookup,
        }

    def unmap(self, reader: _Reader, reason: str) -> None:
        reader.item = DownstreamItem(
            reader.table.layer,
            "unmap",
            "dw_column",
            reader.column.id,
            _column_label(reader.table, reader.column),
            reason,
            {"mapping_id": reader.record.id},
        )
        self.unlinked.add(reader.column.id)

    def rewrite_branch(self, branch: _Branch, names: Renames) -> None:
        if branch.record.id in self.dropped_branches:
            return
        renamed = rename_in_branch(branch.parts, self.platform, names)
        if renamed == branch.parts:
            return
        branch.parts = renamed
        if branch.item is None:
            branch.item = DownstreamItem(
                branch.table.layer,
                "rewrite",
                "dw_table",
                branch.table.id,
                _table_label(branch.table),
                "its table mapping names it; rewritten",
            )
        branch.item.values = {"branch_id": branch.record.id, "parts": dict(renamed)}

    def branch_reason(self, branch: _Branch, names: Renames) -> str | None:
        """Why a branch reads a removed input (``None``: it does not)."""
        parts: dict[str, str | None] = {}
        for part, what in (
            ("driving_input", "it is mapped from it"),
            ("joins", "its join reads it"),
            ("filters", "its filter reads it"),
            ("group_by", "its GROUP BY reads it"),
            ("having", "its HAVING reads it"),
        ):
            parts[part] = branch.parts.get(part)
            if parts[part] and branch_reads(parts, self.platform, names):
                return f"{what}; mapping removed"
        return None

    def drop_branch(self, branch: _Branch, reason: str) -> None:
        self.dropped_branches.add(branch.record.id)
        branch.item = DownstreamItem(
            branch.table.layer,
            "unmap",
            "dw_table",
            branch.table.id,
            _table_label(branch.table),
            reason,
            {"branch_id": branch.record.id},
        )
        self.unlinked.update(self.table_columns(branch.table.id))

    def name_taken(self, table_id: uuid.UUID, name: str, own_id: uuid.UUID) -> bool:
        return bool(
            self.db.scalar(
                sa.select(sa.func.count())
                .select_from(DwColumnRecord)
                .where(
                    DwColumnRecord.table_id == table_id,
                    sa.func.lower(DwColumnRecord.name) == name.lower(),
                    DwColumnRecord.id != own_id,
                )
            )
        )

    def with_schema(self, names: Renames, layer: str) -> Renames:
        schema = self.schemas.get(layer)
        return Renames(names.tables, names.columns, schema.lower() if schema else None)

    def finish(self) -> DownstreamPlan:
        items: list[DownstreamItem] = list(self.columns.values())
        items += [
            r.item
            for r in self.readers.values()
            if r.item is not None and r.record.branch_id not in self.dropped_branches
        ]
        items += [b.item for b in self.branches.values() if b.item is not None]
        rank = {layer: i for i, layer in enumerate(LAYERS)}
        self.out.items = sorted(
            items, key=lambda i: (rank.get(i.layer, 9), i.action not in COLUMN_ACTIONS)
        )
        if self.unlinked:
            self.out.unlinked_columns = self.downstream_of(self.unlinked)
            self.out.kpi_removals.extend(self.unlinked_names(self.out.unlinked_columns))
        return self.out

    def unlinked_names(self, column_ids: set[uuid.UUID]) -> list[Renames]:
        """The Core and Mart names of ``column_ids``: a KPI formula naming one is based on a
        removed input, indirectly."""
        by_layer: dict[str, dict[tuple[str, str], str]] = {}
        self.reads.load_columns(column_ids)
        for column_id in sorted(column_ids):
            found = self.reads.columns[column_id]
            if found is None or found[1].layer not in ("core", "mart"):
                continue
            column, table = found
            names = by_layer.setdefault(table.layer, {})
            names[(table.name.lower(), column.name.lower())] = column.name
        return [self.with_schema(Renames({}, names), layer) for layer, names in by_layer.items()]

    def downstream_of(self, column_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
        """``column_ids`` and every column they feed, through any number of Layers (a table a
        ``uses`` edge reaches brings its columns)."""
        seen = set(column_ids)
        frontier = list(seen)
        while frontier:
            found: set[uuid.UUID] = set()
            for kind, _, _, to_type, to_id in self.reads.edges_from(frontier):
                if kind == "lookup":
                    continue
                if to_type == "dw_column":
                    found.add(to_id)
                elif to_type == "dw_table" and kind == "uses":
                    found.update(self.table_columns(to_id))
            frontier = [c for c in found if c not in seen]
            seen.update(frontier)
        return seen


def _rename_lookup(lookup: dict[str, Any], platform: str, names: Renames) -> dict[str, Any]:
    renamed = dict(lookup)
    renamed["nk_inputs"] = [
        rename_in_expression(t, platform, names) if isinstance(t, str) else t
        for t in lookup.get("nk_inputs") or []
    ]
    if lookup.get("as_of_input"):
        renamed["as_of_input"] = rename_in_expression(lookup["as_of_input"], platform, names)
    return renamed


def _warehouse(db: Session, workspace_id: uuid.UUID) -> DataWarehouseRecord | None:
    return db.scalars(
        sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)
    ).first()


def plan_downstream(
    db: Session,
    workspace_id: uuid.UUID,
    changes: Sequence[StructuralChange],
    *,
    delete_direct_copies: bool = False,
) -> DownstreamPlan:
    """What ``changes`` do to Core and Mart (and what the KPIs need to follow them), in the
    caller's session. A removal is planned while the removed object still has its lineage
    edges (before it is deleted). An empty plan before the Data Warehouse is set up."""
    warehouse = _warehouse(db, workspace_id)
    if warehouse is None or not changes:
        return DownstreamPlan()
    planner = _Planner(db, warehouse, delete_direct_copies=delete_direct_copies)
    return planner.run(changes)


def plan_each_downstream(
    db: Session,
    workspace_id: uuid.UUID,
    changes: Sequence[Sequence[StructuralChange]],
    *,
    delete_direct_copies: bool = False,
) -> list[DownstreamPlan]:
    """One plan per entry of ``changes``, each the plan ``plan_downstream`` makes for that
    entry alone (what each Source change reaches: the same plan as opening the row)."""
    warehouse = _warehouse(db, workspace_id)
    if warehouse is None:
        return [DownstreamPlan() for _ in changes]
    reads = PlanReads(db, warehouse)
    reads.warm(c.object_id for entry in changes for c in entry if c.object_type == "dw_column")
    tables = [c.object_id for entry in changes for c in entry if c.object_type == "dw_table"]
    if tables:
        for column_id, table_id in _in_chunks(
            db,
            list(dict.fromkeys(tables)),
            lambda chunk: sa.select(DwColumnRecord.id, DwColumnRecord.table_id).where(
                DwColumnRecord.table_id.in_(chunk)
            ),
        ):
            reads.table_columns.setdefault(table_id, []).append(column_id)
        for table_id in tables:
            reads.table_columns.setdefault(table_id, [])
        reads.warm(c for t in tables for c in reads.table_columns[t])
    return [
        _Planner(db, warehouse, delete_direct_copies=delete_direct_copies, reads=reads).run(entry)
        if entry
        else DownstreamPlan()
        for entry in changes
    ]


# -- applying ---------------------------------------------------------------------------


def apply_downstream(
    db: Session, user: User, workspace_id: uuid.UUID, plan: DownstreamPlan, *, at: datetime
) -> None:
    """Apply the plan's Staging, Core and Mart items in the caller's transaction, each
    audited and recorded in Activity as ``user``'s. A mapping or branch is re-derived as a
    save derives it (its lineage edges replaced); text that still names something missing is
    kept with a ``broken_reference`` error and no edges."""
    warehouse = _warehouse(db, workspace_id)
    if warehouse is None:
        return
    for item in plan.items:
        if item.layer == "kpi":
            continue
        if item.action == "needs_review":
            continue  # a note for the person, nothing to apply
        if item.object_type == "dw_column" and item.action in COLUMN_ACTIONS:
            _apply_column(db, user, workspace_id, item, at)
        elif "branch_id" in item.values:
            _apply_branch(db, user, workspace_id, warehouse, item, at)
        else:
            _apply_mapping(db, user, workspace_id, warehouse, item, at)
    db.flush()


def _activity(
    db: Session,
    user: User,
    workspace_id: uuid.UUID,
    verb: str,
    object_id: uuid.UUID,
    label: str,
    item: DownstreamItem,
    table_id: uuid.UUID,
    at: datetime,
) -> None:
    """Activity names the object as it is now (``item.label`` is its name before)."""
    record_activity(
        db,
        workspace_id=workspace_id,
        actor_id=user.id,
        verb=verb,
        object_type=verb.split(".")[0],
        object_id=object_id,
        object_label=label,
        details={"layer": item.layer, "table_id": str(table_id), "downstream": item.reason},
        at=at,
    )


def _apply_column(
    db: Session, user: User, workspace_id: uuid.UUID, item: DownstreamItem, at: datetime
) -> None:
    column = db.get(DwColumnRecord, item.object_id)
    table = db.get(DwTableRecord, item.values["table_id"])
    if column is None or table is None:
        return
    if item.action == "delete":
        from .model_service import editing_rules  # the editor builds on this module

        editing_rules(lambda: at)._delete_column(db, user, workspace_id, table, column, at)
        return
    fields = {k: v for k, v in item.values.items() if k != "table_id"}
    old = {f: getattr(column, f) for f in fields}
    for f, value in fields.items():
        setattr(column, f, value)
    if "name" in fields:
        _rename_default(table, old["name"], fields["name"])
    new = dict(fields)
    column.version += 1
    column.updated_at = at
    db.flush()
    record_audit(
        db,
        workspace_id=workspace_id,
        actor_id=user.id,
        entity_type="dw_column",
        entity_id=column.id,
        action="edit",
        object_name=audit_names.column_name(db, column),
        old=old,
        new=new,
        at=at,
        via="propagation",
    )
    _activity(
        db, user, workspace_id, "dw_column.updated", column.id, column.name, item, table.id, at
    )


def _rename_default(table: DwTableRecord, old: str, new: str) -> None:
    """Keep the unknown member's defaults pointing at the renamed column."""
    member = table.unknown_member
    if not member or old not in member.get("defaults", {}):
        return
    defaults = dict(member["defaults"])
    defaults[new] = defaults.pop(old)
    table.unknown_member = {**member, "defaults": defaults}


def _helpers(db: Session):  # type: ignore[no-untyped-def]
    """A ``MappingService`` for its SQL helpers (parse, resolve, derive edges), which work in
    the session they are given and authorize nothing."""
    from .mapping_service import MappingService  # the mapping editor builds on this module

    return MappingService(db.get_bind(), workspaces=None, clock=None)  # type: ignore[arg-type]


def _broken(message: str) -> dict[str, Any]:
    return {"unparsed": False, "errors": [{"code": "broken_reference", "message": message}]}


def _apply_mapping(
    db: Session,
    user: User,
    workspace_id: uuid.UUID,
    warehouse: DataWarehouseRecord,
    item: DownstreamItem,
    at: datetime,
) -> None:
    record = db.get(ColumnMappingRecord, item.values["mapping_id"])
    if record is None:
        return  # its branch or column went with an earlier item
    column = db.get(DwColumnRecord, record.dw_column_id)
    table = db.get(DwTableRecord, column.table_id) if column is not None else None
    if column is None or table is None:  # pragma: no cover - the mapping goes with them
        return
    fields = ("mapping_type", "sql_expression", "lookup")
    old = {f: getattr(record, f) for f in fields}
    helpers = _helpers(db)
    parsed = dimension = None
    inputs: dict[Any, Any] = {}
    validation: dict[str, Any] = {"unparsed": False, "errors": []}
    if item.action == "unmap":
        record.mapping_type, record.sql_expression, record.lookup = "unmapped", "", None
    else:
        record.sql_expression = item.values["sql_expression"]
        record.lookup = item.values["lookup"]
        try:
            if record.mapping_type == "lookup":
                record.lookup, parsed, dimension = helpers._lookup(
                    db, warehouse, table, column, record.lookup
                )
            else:
                parsed, validation = helpers._parse(
                    warehouse, record.mapping_type, record.sql_expression
                )
            inputs = helpers._resolve(db, warehouse, table, parsed) if parsed else {}
        except ApiError as exc:
            parsed, dimension, inputs = None, None, {}
            validation = _broken(exc.message)
    record.validation = validation
    record.updated_by = user.id
    record.updated_at = at
    record.version += 1
    db.flush()
    helpers._replace_edges(db, record, table, parsed, inputs, dimension)
    new = {f: getattr(record, f) for f in fields}
    changed = [f for f in fields if old[f] != new[f]]
    record_audit(
        db,
        workspace_id=workspace_id,
        actor_id=user.id,
        entity_type="column_mapping",
        entity_id=record.id,
        action="edit",
        object_name=audit_names.column_name(db, record.dw_column_id),
        old={f: old[f] for f in changed},
        new={f: new[f] for f in changed},
        at=at,
        via="propagation",
    )
    label = f"{table.name}.{column.name}"
    _activity(
        db, user, workspace_id, "column_mapping.updated", record.id, label, item, table.id, at
    )


def _apply_branch(
    db: Session,
    user: User,
    workspace_id: uuid.UUID,
    warehouse: DataWarehouseRecord,
    item: DownstreamItem,
    at: datetime,
) -> None:
    branch = db.get(MappingBranchRecord, item.values["branch_id"])
    table = db.get(DwTableRecord, item.object_id)
    if branch is None or table is None:
        return
    old = {"name": branch.name, **{p: getattr(branch, p) for p in BRANCH_PARTS}}
    if item.action == "unmap":
        # The branch goes with its column mappings and lineage edges.
        db.delete(branch)
        db.flush()
        record_audit(
            db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="mapping_branch",
            entity_id=item.values["branch_id"],
            action="delete",
            object_name=f"{audit_names.table_name(db, table)} / {old['name']}",
            old=old,
            new=None,
            at=at,
            via="propagation",
        )
        _activity(
            db,
            user,
            workspace_id,
            "mapping_branch.deleted",
            item.values["branch_id"],
            f"{table.name}: {old['name']}",
            item,
            table.id,
            at,
        )
        return
    parts = item.values["parts"]
    for part in BRANCH_PARTS:
        setattr(branch, part, parts.get(part))
    helpers = _helpers(db)
    fields = {"name": branch.name, **{p: getattr(branch, p) for p in BRANCH_PARTS}}
    try:
        _, parsed = helpers._branch_values(db, warehouse, table, fields)
        helpers._replace_branch_edges(db, warehouse, table, branch, parsed)
    except ApiError:
        # Still naming something missing: keep the text; validation reports it.
        db.execute(sa.delete(LineageEdgeRecord).where(LineageEdgeRecord.branch_id == branch.id))
    branch.version += 1
    branch.updated_at = at
    db.flush()
    changed = [p for p in BRANCH_PARTS if old[p] != fields[p]]
    record_audit(
        db,
        workspace_id=workspace_id,
        actor_id=user.id,
        entity_type="mapping_branch",
        entity_id=branch.id,
        action="edit",
        object_name=audit_names.branch_name(db, branch),
        old={p: old[p] for p in changed},
        new={p: fields[p] for p in changed},
        at=at,
        via="propagation",
    )
    label = f"{table.name}: {branch.name}"
    _activity(
        db, user, workspace_id, "mapping_branch.updated", branch.id, label, item, table.id, at
    )
