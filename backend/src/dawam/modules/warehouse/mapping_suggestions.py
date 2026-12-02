"""The AI's mapping suggestions for the Core and Mart Layers (spec §6.9 "AI generation", story
101), reviewed in Mappings > Suggested.

A mapping draft job checks the model's answer with ``MappingDraftService.plan`` and hands the
plan to ``MappingSuggestionService.replace``: one ``mapping_suggestions`` row per change,
compared with the mappings as they are, replacing the Layer's waiting rows (or only those of
the tables a run drafted). A row is

- ``branch``: a branch that does not exist yet, with every column mapping (and lookup) in it;
- ``mapping``: a column that is unmapped in an existing branch;
- ``rule``: the integration rule and match keys of a table fed by two or more branches (it
  needs the waiting branches it combines);
- ``change``: a different value for a mapping or table rule the AI wrote and nobody edited;
- ``conflict``: the same for one a member wrote or edited by hand (``edited_fields``).

Owners and editors accept or reject each row. Accepting checks what the row needs (409
``suggestion_blocked``), that what it changes is as it was (409 ``suggestion_stale``) and
everything a save checks, then applies it as the AI's: the values are stored as ``generated``
and their fields are no longer edited, so a later run may suggest a change to them. Rejecting
deletes the row and every row that needs it: nothing is remembered. No Change Set is made.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.changesets import AppliedChange, AppliedChangeSet, ChangeSetAppliedHook
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .mapping_draft import MappingDraftPlan, PlannedTable, _derive
from .mapping_service import MappingService, is_system_column
from .model_service import MODEL_LAYERS
from .tables import (
    DELETED,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    MappingBranchRecord,
    MappingSuggestionRecord,
    TableMappingRecord,
)

logger = logging.getLogger(__name__)

COMPARED = ("mapping_type", "sql_expression", "lookup")
"""The fields of a mapping a run compares: a reworded rule alone is no change."""
MAPPING_FIELDS = ("mapping_type", "rule_text", "sql_expression", "lookup")
RULE_FIELDS = ("integration_rule", "match_keys")
BRANCH_PARTS = ("driving_input", "joins", "filters", "group_by", "having")
AI = {"kind": "mapping_draft"}
"""The scope an accepted suggestion is reported under to whoever follows applied changes."""


@dataclass(frozen=True)
class MappingSuggestion:
    id: uuid.UUID
    layer: str
    kind: str
    position: int
    table_id: uuid.UUID
    table_name: str
    table_kind: str
    branch_count: int
    """The table's branches today."""
    branch_name: str | None
    column_name: str | None
    depends_on: list[uuid.UUID]
    branch: dict[str, Any] | None = None
    """A new branch: its fields and ``columns`` (``column_name``, ``data_type``,
    ``mapping_type``, ``sql_expression``, ``rule_text``, ``lookup``), every mappable column
    of the table, unmapped ones included."""
    mapping: dict[str, Any] | None = None
    """A new or changed mapping: the AI's value."""
    current: dict[str, Any] | None = None
    """A change or conflict: the value now."""
    rule: dict[str, Any] | None = None
    """A table rule (new or changed): the AI's ``{integration_rule, match_keys}``."""
    job_id: uuid.UUID | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class MappingDraftReadiness:
    set_up: bool
    has_tables: bool
    """The Layer has a table to map (not only DAWAM's generated ones)."""


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Suggestion not found.")


def _stale(table: str) -> ApiError:
    return ApiError(
        409,
        "suggestion_stale",
        f"The mappings changed since this was suggested: reject it, or redraft {table}.",
    )


def _snapshot(record: ColumnMappingRecord | None) -> dict[str, Any] | None:
    if record is None:
        return None
    return {f: getattr(record, f) for f in MAPPING_FIELDS}


def _rule_of(mapping: TableMappingRecord | None) -> dict[str, Any]:
    if mapping is None:
        return {"integration_rule": None, "match_keys": []}
    return {"integration_rule": mapping.integration_rule, "match_keys": list(mapping.match_keys)}


def _is_conflict(record: ColumnMappingRecord | TableMappingRecord, fields: Sequence[str]) -> bool:
    """A member wrote it (nothing generated) or edited one of these fields since the AI."""
    return record.generated is None or bool(set(fields) & set(record.edited_fields or []))


def _branches(db: Session, table_id: uuid.UUID) -> list[MappingBranchRecord]:
    return list(
        db.scalars(
            sa.select(MappingBranchRecord)
            .join(TableMappingRecord, TableMappingRecord.id == MappingBranchRecord.table_mapping_id)
            .where(TableMappingRecord.dw_table_id == table_id)
            .order_by(MappingBranchRecord.ordinal)
        )
    )


def _table_mapping(db: Session, table_id: uuid.UUID) -> TableMappingRecord | None:
    return db.scalars(
        sa.select(TableMappingRecord).where(TableMappingRecord.dw_table_id == table_id)
    ).first()


def suggestion_rows(
    db: Session, planned: PlannedTable, *, layer: str, at: datetime, job_id: uuid.UUID | None
) -> list[MappingSuggestionRecord]:
    """The rows of one drafted table, compared with its mappings as they are now."""
    rows: list[MappingSuggestionRecord] = []

    def add(kind: str, **fields: Any) -> MappingSuggestionRecord:
        row = MappingSuggestionRecord(
            id=uuid.uuid4(),
            layer=layer,
            kind=kind,
            position=len(rows),
            table_id=planned.table_id,
            table_name=planned.name,
            job_id=job_id,
            created_at=at,
            depends_on=[],
            **fields,
        )
        rows.append(row)
        return row

    existing = {b.name.lower(): b for b in _branches(db, planned.table_id)}
    new_branches: list[MappingSuggestionRecord] = []
    for branch in planned.branches:
        record = existing.get(str(branch.values["name"]).lower())
        if record is None:
            new_branches.append(
                add(
                    "branch",
                    branch_name=branch.values["name"],
                    column_name=None,
                    payload={"branch": dict(branch.values), "columns": list(branch.columns)},
                    base_values={"exists": False},
                )
            )
            continue
        mappings = {
            m.dw_column_id: m
            for m in db.scalars(
                sa.select(ColumnMappingRecord).where(ColumnMappingRecord.branch_id == record.id)
            )
        }
        for column in branch.columns:
            current = mappings.get(uuid.UUID(column["column_id"]))
            wanted = {f: column[f] for f in MAPPING_FIELDS}
            payload = {
                "branch_id": str(record.id),
                "column_id": column["column_id"],
                "mapping": wanted,
            }
            if current is None or current.mapping_type == "unmapped":
                kind = "mapping"
            else:
                differ = [f for f in COMPARED if getattr(current, f) != wanted[f]]
                if not differ:
                    continue
                kind = "conflict" if _is_conflict(current, differ) else "change"
            add(
                kind,
                branch_name=record.name,
                column_name=column["column_name"],
                payload=payload,
                base_values=_snapshot(current),
            )
    if planned.rule is not None and len(existing) + len(new_branches) >= 2:
        mapping = _table_mapping(db, planned.table_id)
        current_rule = _rule_of(mapping)
        if current_rule != planned.rule:
            if mapping is None or (
                not current_rule["integration_rule"] and not current_rule["match_keys"]
            ):
                kind = "rule"
            else:
                differ = [f for f in RULE_FIELDS if current_rule[f] != planned.rule[f]]
                kind = "conflict" if _is_conflict(mapping, differ) else "change"
            row = add(
                kind,
                branch_name=None,
                column_name=None,
                payload=dict(planned.rule),
                base_values=current_rule,
            )
            row.depends_on = [str(b.id) for b in new_branches]
    return rows


class MappingSuggestionService:
    """Stores, lists, accepts and rejects the AI's mapping suggestions. Every method that acts
    for a user authorizes through the workspaces module's policy."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        on_applied: ChangeSetAppliedHook | None = None,
    ) -> None:
        """``on_applied`` hears of what an accept applied, as of an applied Change Set, so a
        newly mapped Mart column re-points its KPIs as it always has."""
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._on_applied = on_applied

    def _warehouse(self, db: Session, workspace_id: uuid.UUID) -> DataWarehouseRecord | None:
        return db.scalars(
            sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)
        ).first()

    # -- runs -----------------------------------------------------------------------

    def readiness(self, workspace_id: uuid.UUID, layer: str) -> MappingDraftReadiness:
        """Whether the Data Warehouse is set up and the Layer has a table to map (the caller
        authorized)."""
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            if warehouse is None:
                return MappingDraftReadiness(False, False)
            table = db.scalar(
                sa.select(DwTableRecord.id).where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer == layer,
                    DwTableRecord.kind != "generated",
                    DwTableRecord.status == "present",
                )
            )
            return MappingDraftReadiness(True, table is not None)

    def replace(
        self,
        workspace_id: uuid.UUID,
        plan: MappingDraftPlan,
        *,
        layer: str,
        table_ids: Sequence[uuid.UUID] | None = None,
        job_id: uuid.UUID | None = None,
    ) -> list[uuid.UUID]:
        """Store a run's plan as the Layer's waiting suggestions: they replace every waiting
        one of the Layer, or with ``table_ids`` only those tables'. The new ids."""
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            if warehouse is None:
                raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
            gone = sa.delete(MappingSuggestionRecord).where(
                MappingSuggestionRecord.data_warehouse_id == warehouse.id,
                MappingSuggestionRecord.layer == layer,
            )
            if table_ids is not None:
                gone = gone.where(MappingSuggestionRecord.table_id.in_(list(table_ids)))
            db.execute(gone)
            start = (
                db.scalar(
                    sa.select(sa.func.max(MappingSuggestionRecord.position) + 1).where(
                        MappingSuggestionRecord.data_warehouse_id == warehouse.id,
                        MappingSuggestionRecord.layer == layer,
                    )
                )
                or 0
            )
            at = self._clock()
            ids: list[uuid.UUID] = []
            for planned in plan.tables:
                for row in suggestion_rows(db, planned, layer=layer, at=at, job_id=job_id):
                    row.data_warehouse_id = warehouse.id
                    row.position = start + len(ids)
                    db.add(row)
                    ids.append(row.id)
            return ids

    # -- reading --------------------------------------------------------------------

    def list(self, user: User, workspace_id: uuid.UUID, layer: str) -> list[MappingSuggestion]:
        """The Layer's waiting suggestions, in the order they were suggested (owners and
        editors)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            if warehouse is None:
                return []
            rows = list(
                db.scalars(
                    sa.select(MappingSuggestionRecord)
                    .where(
                        MappingSuggestionRecord.data_warehouse_id == warehouse.id,
                        MappingSuggestionRecord.layer == layer,
                    )
                    .order_by(MappingSuggestionRecord.position, MappingSuggestionRecord.id)
                )
            )
            return _Views(db, rows).all()

    # -- deciding -------------------------------------------------------------------

    def accept(self, user: User, workspace_id: uuid.UUID, suggestion_id: uuid.UUID) -> None:
        """Apply one suggestion as the AI's and remove it (owners and editors). 409
        ``suggestion_blocked`` while a suggestion it needs waits; 409 ``suggestion_stale``
        when what it changes changed since; 422 ``invalid_mapping`` when a save would refuse
        it; 404 ``not_found``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        at = self._clock()
        with Session(self._engine) as db, db.begin():
            warehouse, row = self._row(db, workspace_id, suggestion_id)
            waiting = list(
                db.scalars(
                    sa.select(MappingSuggestionRecord).where(
                        MappingSuggestionRecord.data_warehouse_id == warehouse.id,
                        MappingSuggestionRecord.id.in_([uuid.UUID(d) for d in row.depends_on]),
                    )
                )
            )
            if waiting:
                names = [f"branch {w.branch_name}" for w in waiting]
                raise ApiError(
                    409,
                    "suggestion_blocked",
                    f"Accept {' and '.join(names)} first.",
                    {"needs": [str(w.id) for w in waiting]},
                )
            table = db.scalars(
                sa.select(DwTableRecord)
                .where(
                    DwTableRecord.id == row.table_id,
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer.in_(MODEL_LAYERS),
                    DwTableRecord.status != DELETED,
                )
                .with_for_update()
            ).first()
            if table is None:
                raise _stale(row.table_name)
            apply = _Apply(db, warehouse, table, user, workspace_id, at)
            if row.kind == "branch":
                change = apply.branch(row)
            elif row.column_name is None:
                change = apply.rule(row)
            else:
                change = apply.mapping(row)
            record_audit(
                db,
                workspace_id=workspace_id,
                actor_id=user.id,
                entity_type=change.entity_type,
                entity_id=change.entity_id,
                old=change.old,
                new=change.new,
                at=at,
                via="ai",
            )
            db.delete(row)
            db.flush()
            done = AppliedChangeSet(row.id, workspace_id, "ai", dict(AI), [change])
        if self._on_applied is not None:
            try:
                self._on_applied(user, done)
            except Exception:  # the accept stands, as after an applied Change Set
                logger.exception(
                    "following an accepted mapping suggestion failed",
                    extra={"suggestion_id": str(suggestion_id)},
                )

    def reject(
        self, user: User, workspace_id: uuid.UUID, suggestion_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """Delete one suggestion and every waiting one that needs it (owners and editors):
        the ids removed. Nothing is remembered. 404 ``not_found``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse, row = self._row(db, workspace_id, suggestion_id)
            rows = list(
                db.scalars(
                    sa.select(MappingSuggestionRecord).where(
                        MappingSuggestionRecord.data_warehouse_id == warehouse.id,
                        MappingSuggestionRecord.layer == row.layer,
                    )
                )
            )
            gone = {str(row.id)}
            grew = True
            while grew:
                grew = False
                for other in rows:
                    if str(other.id) not in gone and gone & set(other.depends_on):
                        gone.add(str(other.id))
                        grew = True
            db.execute(
                sa.delete(MappingSuggestionRecord).where(
                    MappingSuggestionRecord.id.in_([uuid.UUID(g) for g in gone])
                )
            )
            return [r.id for r in rows if str(r.id) in gone]

    def _row(
        self, db: Session, workspace_id: uuid.UUID, suggestion_id: uuid.UUID
    ) -> tuple[DataWarehouseRecord, MappingSuggestionRecord]:
        warehouse = self._warehouse(db, workspace_id)
        if warehouse is None:
            raise _not_found()
        row = db.scalars(
            sa.select(MappingSuggestionRecord)
            .where(
                MappingSuggestionRecord.id == suggestion_id,
                MappingSuggestionRecord.data_warehouse_id == warehouse.id,
            )
            .with_for_update()
        ).first()
        if row is None:
            raise _not_found()
        return warehouse, row


class _Apply:
    """Applies one accepted suggestion to its table, as the AI's: checked as a save is, the
    lineage derived as a save derives it, the values kept as ``generated``."""

    def __init__(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        table: DwTableRecord,
        user: User,
        workspace_id: uuid.UUID,
        at: datetime,
    ) -> None:
        self._db = db
        self._warehouse = warehouse
        self._table = table
        self._user = user
        self._at = at
        # The private MappingService helpers (parse, resolve, check) are shared on purpose,
        # so an accept is checked exactly as a save is; they authorize nothing.
        self._helpers = MappingService(db.get_bind(), workspaces=None, clock=None)  # type: ignore[arg-type]

    def branch(self, row: MappingSuggestionRecord) -> AppliedChange:
        db, table, helpers = self._db, self._table, self._helpers
        spec = row.payload["branch"]
        if any(b.name.lower() == str(spec["name"]).lower() for b in _branches(db, table.id)):
            raise _stale(table.name)
        mapping = helpers._table_mapping(db, table, self._at)
        values, parts = helpers._branch_values(db, self._warehouse, table, spec)
        last = db.scalar(
            sa.select(sa.func.max(MappingBranchRecord.ordinal)).where(
                MappingBranchRecord.table_mapping_id == mapping.id
            )
        )
        branch = MappingBranchRecord(
            id=uuid.uuid4(),
            table_mapping_id=mapping.id,
            ordinal=(last or 0) + 1,
            created_at=self._at,
            updated_at=self._at,
            version=1,
            edited_fields=[],
            generated={f: values[f] for f in BRANCH_PARTS},
            **values,
        )
        db.add(branch)
        db.flush()
        helpers._replace_branch_edges(db, self._warehouse, table, branch, parts)
        mapped: list[str] = []
        for entry in row.payload["columns"]:
            column = self._column(entry["column_id"])
            if column is None:
                continue  # dropped since: the branch leaves it unmapped
            self._write(mapping, branch, column, None, entry)
            mapped.append(str(column.id))
        # ``mapped_column_ids`` lets propagation follow newly mapped columns after the commit.
        return AppliedChange(
            "mapping_branch",
            branch.id,
            None,
            {**values, "mapped_column_ids": mapped},
            f"{table.name}: {branch.name}",
        )

    def mapping(self, row: MappingSuggestionRecord) -> AppliedChange:
        db, table = self._db, self._table
        mapping = _table_mapping(db, table.id)
        branch = db.scalars(
            sa.select(MappingBranchRecord)
            .where(
                MappingBranchRecord.id == uuid.UUID(row.payload["branch_id"]),
                MappingBranchRecord.table_mapping_id == (mapping.id if mapping else None),
            )
            .with_for_update()
        ).first()
        column = self._column(row.payload["column_id"])
        if mapping is None or branch is None or column is None:
            raise _stale(table.name)
        record = db.scalars(
            sa.select(ColumnMappingRecord)
            .where(
                ColumnMappingRecord.dw_column_id == column.id,
                ColumnMappingRecord.branch_id == branch.id,
            )
            .with_for_update()
        ).first()
        if _snapshot(record) != row.base_values:
            raise _stale(table.name)
        old = _snapshot(record)
        record = self._write(mapping, branch, column, record, row.payload["mapping"])
        new: dict[str, Any] = {
            "column_id": str(column.id),
            "mapped_column_ids": [str(column.id)],
            **(_snapshot(record) or {}),
        }
        return AppliedChange(
            "mapping_branch",
            branch.id,
            {} if old is None else {"column_id": str(column.id), **old},
            new,
            f"{table.name}.{column.name} ({branch.name})",
        )

    def rule(self, row: MappingSuggestionRecord) -> AppliedChange:
        db, table = self._db, self._table
        mapping = self._helpers._table_mapping(db, table, self._at)
        before = _rule_of(mapping)
        if before != row.base_values:
            raise _stale(table.name)
        keys = self._helpers._match_keys(db, table, list(row.payload["match_keys"]))
        mapping.integration_rule = row.payload["integration_rule"]
        mapping.match_keys = keys
        after = _rule_of(mapping)
        mapping.generated = dict(after)
        mapping.edited_fields = [f for f in mapping.edited_fields or [] if f not in RULE_FIELDS]
        mapping.version += 1
        mapping.updated_at = self._at
        db.flush()
        return AppliedChange("table_mapping", mapping.id, before, after, table.name)

    def _column(self, column_id: str) -> DwColumnRecord | None:
        column = self._db.scalars(
            sa.select(DwColumnRecord)
            .where(
                DwColumnRecord.id == uuid.UUID(column_id),
                DwColumnRecord.table_id == self._table.id,
            )
            .with_for_update()
        ).first()
        return None if column is None or is_system_column(column) else column

    def _write(
        self,
        mapping: TableMappingRecord,
        branch: MappingBranchRecord,
        column: DwColumnRecord,
        record: ColumnMappingRecord | None,
        entry: Mapping[str, Any],
    ) -> ColumnMappingRecord:
        db, helpers = self._db, self._helpers
        derived = _derive(helpers, db, self._warehouse, self._table, column, entry)
        if record is None:
            record = ColumnMappingRecord(
                id=uuid.uuid4(),
                table_mapping_id=mapping.id,
                branch_id=branch.id,
                dw_column_id=column.id,
                version=1,
            )
            db.add(record)
        else:
            record.version += 1
        record.mapping_type = derived.mapping_type
        record.rule_text = derived.rule_text
        record.sql_expression = derived.sql
        record.lookup = derived.lookup
        record.validation = derived.validation
        record.generated = _snapshot(record)
        record.edited_fields = []
        record.updated_by = self._user.id
        record.updated_at = self._at
        db.flush()
        helpers._replace_edges(
            db, record, self._table, derived.parsed, derived.inputs, derived.dimension
        )
        return record


class _Views:
    """Rows as the Suggested tab shows them: a new branch with every mappable column of its
    table, a change with the value now."""

    def __init__(self, db: Session, rows: Sequence[MappingSuggestionRecord]) -> None:
        self._rows = rows
        self._pending = {str(r.id) for r in rows}
        table_ids = {r.table_id for r in rows}
        self._kinds: dict[uuid.UUID, str] = {}
        self._branches: dict[uuid.UUID, int] = {}
        self._columns: dict[uuid.UUID, list[DwColumnRecord]] = {}
        self._current: dict[tuple[str, str], dict[str, Any] | None] = {}
        if not table_ids:
            return
        for table in db.scalars(sa.select(DwTableRecord).where(DwTableRecord.id.in_(table_ids))):
            self._kinds[table.id] = table.kind
        for table_id, count in db.execute(
            sa.select(TableMappingRecord.dw_table_id, sa.func.count(MappingBranchRecord.id))
            .join(
                MappingBranchRecord, MappingBranchRecord.table_mapping_id == TableMappingRecord.id
            )
            .where(TableMappingRecord.dw_table_id.in_(table_ids))
            .group_by(TableMappingRecord.dw_table_id)
        ):
            self._branches[table_id] = count
        for column in db.scalars(
            sa.select(DwColumnRecord)
            .where(DwColumnRecord.table_id.in_(table_ids))
            .order_by(DwColumnRecord.ordinal, DwColumnRecord.id)
        ):
            if not is_system_column(column):
                self._columns.setdefault(column.table_id, []).append(column)
        for record in db.scalars(
            sa.select(ColumnMappingRecord).where(
                ColumnMappingRecord.branch_id.in_(
                    [
                        uuid.UUID(r.payload["branch_id"])
                        for r in rows
                        if r.kind in ("change", "conflict") and r.column_name is not None
                    ]
                )
            )
        ):
            self._current[(str(record.branch_id), str(record.dw_column_id))] = _snapshot(record)

    def all(self) -> list[MappingSuggestion]:
        return [self._view(r) for r in self._rows]

    def _view(self, row: MappingSuggestionRecord) -> MappingSuggestion:
        payload = row.payload
        branch = mapping = current = rule = None
        if row.kind == "branch":
            given = {c["column_id"]: c for c in payload["columns"]}
            columns = []
            for column in self._columns.get(row.table_id, []):
                entry = given.get(str(column.id))
                columns.append(
                    {
                        "column_name": column.name,
                        "data_type": {k: v for k, v in column.data_type.items() if v is not None},
                        "mapping_type": entry["mapping_type"] if entry else "unmapped",
                        "sql_expression": entry["sql_expression"] if entry else "",
                        "rule_text": entry["rule_text"] if entry else "",
                        "lookup": entry["lookup"] if entry else None,
                    }
                )
            branch = {**payload["branch"], "columns": columns}
        elif row.column_name is None:
            rule = dict(payload)
            if row.kind != "rule":
                current = dict(row.base_values or {})
        else:
            mapping = dict(payload["mapping"])
            if row.kind != "mapping":
                current = self._current.get(
                    (payload["branch_id"], payload["column_id"]), row.base_values
                )
        return MappingSuggestion(
            id=row.id,
            layer=row.layer,
            kind=row.kind,
            position=row.position,
            table_id=row.table_id,
            table_name=row.table_name,
            table_kind=self._kinds.get(row.table_id, "other"),
            branch_count=self._branches.get(row.table_id, 0),
            branch_name=row.branch_name,
            column_name=row.column_name,
            depends_on=[uuid.UUID(d) for d in row.depends_on if d in self._pending],
            branch=branch,
            mapping=mapping,
            current=current,
            rule=rule,
            job_id=row.job_id,
            created_at=row.created_at,
        )
