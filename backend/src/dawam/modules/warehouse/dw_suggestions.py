"""The AI generator's suggestions for the Core and Mart Layers (spec §6.9 "AI generation",
"Generation provenance", "Regeneration"; stories 88, 98, 98a).

A DW generation job plans a Layer (or one table) with ``GenerationService.plan`` and hands
the plan to ``DwSuggestionService.replace``: one ``dw_suggestions`` row per change the
planner's items make, replacing the Layer's pending rows (or only that table's). A row is a
table to create (with its columns and indexes; a Core fact's foreign-key lookups are part of
it), the built-in date dimension, a column or an index to add to an existing table (an index
needs the new columns it uses), the changed fields of an existing table or column (a rename
included: one row per object, fields a member edited too), or a ``remove`` of a table, column
or index, which lists what accepting it removes with it (``removals``).

Rows are re-checked against the model each time they are read (``_Now``): one that no longer
applies is ``out_of_date`` with the reason, and accepting it is 409 ``suggestion_stale``; one
that would overwrite a member's edit, or an object made by hand, says so (``overwrites``) and
may still be accepted.
DAWAM's own additions are never rows: the audit columns, keys, SCD2 housekeeping columns
and foreign-key names come with the row they belong to, and ``is_conformed`` is recomputed
after every accept.

Owners and editors accept or reject each row. A row that needs another pending row (a
foreign key to a suggested dimension) cannot be accepted before it (409
``suggestion_blocked``); rejecting a row also rejects the rows that need it. Accepting
applies the row through ``DwTableHandler`` / ``DwColumnHandler`` / ``DwIndexHandler`` as the
generator (``GENERATOR``): it stores the generated values and generation keys, and writes a new Core
fact's lookups to Core > Mappings. Rejecting deletes the row: nothing is remembered, and a
later run may suggest it again.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from . import audit_names, removals
from .applied import AppliedChanges, AppliedHook, ProposedItem
from .ddl import index_name
from .downstream import Downstream
from .generation import (
    AUDIT_COLUMNS,
    COLUMN,
    GENERATOR,
    PROVENANCE,
    TABLE,
    DwColumnHandler,
    DwIndexHandler,
    DwTableHandler,
    GenerationPlan,
)
from .indexes import INDEX
from .model_service import (
    _HOUSEKEEPING,
    MODEL_LAYERS,
    _plain,
    _rules,
    audit_columns,
    editing_rules,
    generated_table_name,
    key_name,
)
from .tables import (
    DELETED,
    DataWarehouseRecord,
    DwColumnRecord,
    DwIndexColumnRecord,
    DwIndexRecord,
    DwSuggestionRecord,
    DwTableRecord,
)

logger = logging.getLogger(__name__)

DERIVED = frozenset({"is_conformed", PROVENANCE, AUDIT_COLUMNS, "review_flags"})
"""Derived values and suggestion metadata: never a suggested change of their own."""


@dataclass(frozen=True)
class DwSuggestion:
    id: uuid.UUID
    layer: str
    kind: str
    position: int
    table_id: uuid.UUID
    object_layer: str
    """The Layer of the table it is about (a Mart run may suggest Core's date dimension)."""
    table_name: str
    table_exists: bool
    table_kind: str
    column_name: str | None
    depends_on: list[uuid.UUID]
    table: dict[str, Any] | None = None
    """A new table: its kind, description, grain, fact type, SCD type, aggregate flag and
    columns, DAWAM's included (``dawam``)."""
    column: dict[str, Any] | None = None
    """A new column."""
    index: dict[str, Any] | None = None
    """A new index of an existing table: ``{name, columns, why}``."""
    changes: list[dict[str, Any]] = field(default_factory=list)
    """A change: ``{field, current, suggested}`` per field."""
    removal: dict[str, Any] | None = None
    """A removal: ``{reason, also_removes}``, what accepting it removes with it."""
    job_id: uuid.UUID | None = None
    created_at: datetime | None = None
    out_of_date: str | None = None
    """Why it no longer applies to the model as it is now; it can only be rejected."""
    overwrites: str | None = None
    """What accepting overwrites: ``You edited the name after the last run`` or ``Made by
    hand``."""
    column_id: uuid.UUID | None = None
    """The existing column a change is about (its edit-impact preview is keyed by it)."""
    review_flags: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class DwGenerationReadiness:
    set_up: bool
    core_has_fact: bool


def _blocked(names: Sequence[str]) -> ApiError:
    return ApiError(
        409,
        "suggestion_blocked",
        f"Accept {', '.join(names)} first.",
        {"needs": list(names)},
    )


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Suggestion not found.")


def _split_fields(fields: Mapping[str, Any]) -> list[list[str]]:
    """One suggestion per object: a rename and the fields it changes are one row (#702)."""
    names = [f for f in fields if f not in DERIVED]
    return [names] if names else []


def _existing_names(
    db: Session, items: Sequence[ProposedItem]
) -> tuple[dict[uuid.UUID, str], dict[uuid.UUID, tuple[uuid.UUID, str, str]]]:
    """The names of the existing tables and columns the items change, in one query: table id
    -> name, and column id -> (table id, table name, column name)."""
    table_ids = {
        uuid.UUID(str(i.payload["table_id"]))
        for i in items
        if i.object_type in (COLUMN, INDEX) and i.operation in ("create", "delete")
    } | {i.object_id for i in items if i.object_type == TABLE and i.object_id is not None}
    column_ids = {i.object_id for i in items if i.object_type == COLUMN and i.object_id is not None}
    tables: dict[uuid.UUID, str] = {}
    columns: dict[uuid.UUID, tuple[uuid.UUID, str, str]] = {}
    if not table_ids and not column_ids:
        return tables, columns
    for table_id, table_name, column_id, column_name in db.execute(
        sa.select(DwTableRecord.id, DwTableRecord.name, DwColumnRecord.id, DwColumnRecord.name)
        .outerjoin(
            DwColumnRecord,
            sa.and_(
                DwColumnRecord.table_id == DwTableRecord.id,
                DwColumnRecord.id.in_(column_ids),
            ),
        )
        .where(sa.or_(DwTableRecord.id.in_(table_ids), DwColumnRecord.id.is_not(None)))
    ):
        tables[table_id] = table_name
        if column_id is not None:
            columns[column_id] = (table_id, table_name, column_name)
    return tables, columns


def suggestion_rows(
    db: Session,
    warehouse: DataWarehouseRecord,
    plan: GenerationPlan,
    *,
    layer: str,
    at: datetime,
    job_id: uuid.UUID | None,
) -> list[DwSuggestionRecord]:
    """The rows of a plan, in its order, with their dependencies as row ids. The items
    DAWAM derives (audit columns, ``is_conformed``) make no row."""
    rows: list[DwSuggestionRecord] = []
    by_key: dict[str, list[DwSuggestionRecord]] = {}
    needs: list[tuple[DwSuggestionRecord, Sequence[str]]] = []
    changed: dict[tuple[str, uuid.UUID | None], DwSuggestionRecord] = {}
    items = [i for i in plan.items if not (i.key.startswith("a:") or i.key.endswith(":unconform"))]
    tables, columns = _existing_names(db, items)
    date_name = generated_table_name(_rules(warehouse), "date")

    def add(item: ProposedItem, **fields: Any) -> DwSuggestionRecord:
        row = DwSuggestionRecord(
            id=uuid.uuid4(),
            layer=layer,
            position=len(rows),
            object_type=item.object_type,
            operation=item.operation,
            object_id=item.object_id,
            job_id=job_id,
            created_at=at,
            depends_on=[],
            **fields,
        )
        rows.append(row)
        by_key.setdefault(item.key, []).append(row)
        return row

    for item in items:
        if item.operation == "delete":
            if item.object_type == TABLE:
                table_id, column_name = item.object_id, None
            else:
                table_id = uuid.UUID(str(item.payload["table_id"]))
                column = columns.get(item.object_id) if item.object_type == COLUMN else None
                column_name = column[2] if column else None
            if table_id not in tables:
                continue
            add(
                item,
                kind="remove",
                table_id=table_id,
                table_name=tables[table_id],
                column_name=column_name,
                payload=dict(item.payload),
                base_values=None,
            )
            continue
        if item.operation == "create" and item.object_type == TABLE:
            builtin = item.payload.get("builtin") is not None
            row = add(
                item,
                kind="date" if builtin else "table",
                table_id=uuid.UUID(item.payload["id"]),
                table_name=date_name if builtin else item.payload["name"],
                column_name=None,
                payload=dict(item.payload),
                base_values=None,
            )
            needs.append((row, item.depends_on))
            continue
        if item.operation == "create" and item.object_type == INDEX:
            table_id = uuid.UUID(str(item.payload["table_id"]))
            if table_id not in tables:
                continue
            row = add(
                item,
                kind="index",
                table_id=table_id,
                table_name=tables[table_id],
                column_name=None,
                payload=dict(item.payload),
                base_values=None,
            )
            needs.append((row, item.depends_on))
            continue
        if item.operation == "create":
            table_id = uuid.UUID(str(item.payload["table_id"]))
            if table_id not in tables:
                continue
            row = add(
                item,
                kind="column",
                table_id=table_id,
                table_name=tables[table_id],
                column_name=item.payload["name"],
                payload=dict(item.payload),
                base_values=None,
            )
            needs.append((row, item.depends_on))
            continue
        if item.object_type == TABLE:
            if item.object_id not in tables:
                continue
            table_id, name, column_name = item.object_id, tables[item.object_id], None
        else:
            if item.object_id not in columns:
                continue
            table_id, name, column_name = columns[item.object_id]
        base = dict(item.base_values or {})
        flags = item.payload.get("review_flags")
        for group in _split_fields(item.payload):
            changes = {f: item.payload[f] for f in group}
            if flags:
                changes["review_flags"] = flags
            merged = changed.get((item.object_type, item.object_id))
            if merged is not None:
                # The fields a member overrode come as their own item: one row per object.
                merged.payload = {**merged.payload, **changes}
                merged.base_values = {
                    **(merged.base_values or {}),
                    **{f: base.get(f) for f in group},
                }
                by_key.setdefault(item.key, []).append(merged)
                if "references_table_id" in group:
                    needs.append((merged, item.depends_on))
                continue
            row = add(
                item,
                kind="change",
                table_id=table_id,
                table_name=name,
                column_name=column_name,
                payload={**changes, PROVENANCE: item.payload.get(PROVENANCE)},
                base_values={f: base.get(f) for f in group},
            )
            changed[(item.object_type, item.object_id)] = row
            if "references_table_id" in group:
                needs.append((row, item.depends_on))
    for row, keys in needs:
        ids = [str(r.id) for k in keys for r in by_key.get(k, []) if r.id != row.id]
        row.depends_on = list(dict.fromkeys(ids))
    return rows


class DwSuggestionService:
    """Stores, lists, accepts and rejects the generator's suggestions. Every method that acts
    for a user authorizes through the workspaces module's policy."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        on_applied: AppliedHook | None = None,
        downstream: Downstream | None = None,
    ) -> None:
        """``on_applied`` hears of what an accept applied, so a rename propagates."""
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._on_applied = on_applied
        self._downstream = downstream

    def _warehouse(self, db: Session, workspace_id: uuid.UUID) -> DataWarehouseRecord | None:
        return db.scalars(
            sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)
        ).first()

    # -- runs -----------------------------------------------------------------------

    def readiness(self, workspace_id: uuid.UUID) -> DwGenerationReadiness:
        """Whether the Data Warehouse is set up and Core has a fact (the caller authorized)."""
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            if warehouse is None:
                return DwGenerationReadiness(False, False)
            fact = db.scalar(
                sa.select(DwTableRecord.id).where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer == "core",
                    DwTableRecord.kind == "fact",
                    DwTableRecord.status != DELETED,
                )
            )
            return DwGenerationReadiness(True, fact is not None)

    def replace(
        self,
        workspace_id: uuid.UUID,
        plan: GenerationPlan,
        *,
        layer: str,
        job_id: uuid.UUID | None = None,
    ) -> list[uuid.UUID]:
        """Store a run's plan as the Layer's pending suggestions: they replace every
        pending one of the Layer. The new ids."""
        with Session(self._engine) as db, db.begin():
            warehouse = self._warehouse(db, workspace_id)
            if warehouse is None:
                raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
            gone = sa.delete(DwSuggestionRecord).where(
                DwSuggestionRecord.data_warehouse_id == warehouse.id,
                DwSuggestionRecord.layer == layer,
            )
            db.execute(gone)
            rows = suggestion_rows(
                db, warehouse, plan, layer=layer, at=self._clock(), job_id=job_id
            )
            for row in rows:
                row.data_warehouse_id = warehouse.id
                db.add(row)
            return [r.id for r in rows]

    # -- reading --------------------------------------------------------------------

    def list(self, user: User, workspace_id: uuid.UUID, layer: str) -> list[DwSuggestion]:
        """The Layer's pending suggestions, in the order they were suggested (owners and
        editors)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = self._warehouse(db, workspace_id)
            if warehouse is None:
                return []
            rows = list(
                db.scalars(
                    sa.select(DwSuggestionRecord)
                    .where(
                        DwSuggestionRecord.data_warehouse_id == warehouse.id,
                        DwSuggestionRecord.layer == layer,
                    )
                    .order_by(DwSuggestionRecord.position, DwSuggestionRecord.id)
                )
            )
            return _Views(db, warehouse, rows, _Now(db, warehouse, rows, rows)).all()

    # -- deciding -------------------------------------------------------------------

    def accept(self, user: User, workspace_id: uuid.UUID, suggestion_id: uuid.UUID) -> None:
        """Apply one suggestion as the generator and remove it (owners and editors). 409
        ``suggestion_blocked`` while a suggestion it needs is pending; 409
        ``suggestion_stale`` when a field it changes changed since; 404 ``not_found``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        at = self._clock()
        if self._accept_removal(user, workspace_id, suggestion_id, at):
            return
        with Session(self._engine) as db, db.begin():
            warehouse, row = self._row(db, workspace_id, suggestion_id)
            pending = list(
                db.scalars(
                    sa.select(DwSuggestionRecord).where(
                        DwSuggestionRecord.data_warehouse_id == warehouse.id,
                        DwSuggestionRecord.id.in_([uuid.UUID(d) for d in row.depends_on]),
                    )
                )
            )
            if pending:
                raise _blocked([_qualified(p) for p in pending])
            _refuse_out_of_date(db, warehouse, row)
            handler: DwTableHandler | DwColumnHandler | DwIndexHandler = (
                DwTableHandler()
                if row.object_type == TABLE
                else DwIndexHandler()
                if row.object_type == INDEX
                else DwColumnHandler()
            )
            if row.base_values and row.object_id is not None:
                current = handler.current_values(
                    db, workspace_id, row.object_id, list(row.base_values)
                )
                changed = (
                    None
                    if current is None
                    else [f for f, v in row.base_values.items() if current.get(f) != v]
                )
                if current is None or changed:
                    raise ApiError(
                        409,
                        "suggestion_stale",
                        "The model changed since this was suggested: reject it, or generate again.",
                    )
            handler.validate(db, workspace_id, row.operation, row.object_id, row.payload)
            _conform_before(db, warehouse, row)
            applied = handler.apply(
                db,
                workspace_id,
                row.operation,
                row.object_id,
                row.payload,
                at=at,
                scope=GENERATOR,
            )
            table = db.get(DwTableRecord, row.table_id)
            rules = editing_rules(lambda: at)
            created = row.object_type == TABLE and row.operation == "create"
            if table is not None and table.kind != "generated" and not created:
                # DAWAM's audit columns come with any accepted change to a table.
                rules._sync_audit(db, None, workspace_id, warehouse, table, at)
            _recompute_conformed(db, warehouse)
            if applied.old != applied.new:
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    entity_type=applied.entity_type,
                    entity_id=applied.entity_id,
                    action="accept",
                    object_name=audit_names.object_name(db, applied.entity_type, applied.entity_id)
                    or audit_names.suggested_name(
                        warehouse, row.layer, row.table_name, row.column_name
                    ),
                    old=applied.old,
                    new=applied.new,
                    at=at,
                    via="ai",
                )
            db.delete(row)
            db.flush()
            done = AppliedChanges(workspace_id, [applied])
        if applied.old != applied.new and self._on_applied is not None:
            try:
                self._on_applied(user, done)
            except Exception:  # the accept stands
                logger.exception(
                    "following an accepted suggestion failed",
                    extra={"suggestion_id": str(suggestion_id)},
                )

    def _accept_removal(
        self, user: User, workspace_id: uuid.UUID, suggestion_id: uuid.UUID, at: datetime
    ) -> bool:
        """Accept a removal: the object and what goes with it, as the model is now (a part a
        member already removed or changed is no longer in it), announced as a manual delete
        is. Owners and editors may accept any removal, a table's included. Checked in this
        order: 409 ``suggestion_blocked`` while a suggestion it needs is pending; 409
        ``suggestion_stale`` once the object itself is gone. False: not a removal."""
        with Session(self._engine) as db, db.begin():
            warehouse, row = self._row(db, workspace_id, suggestion_id)
            if row.kind != "remove":
                return False
            assert row.object_id is not None
            pending = list(
                db.scalars(
                    sa.select(DwSuggestionRecord).where(
                        DwSuggestionRecord.data_warehouse_id == warehouse.id,
                        DwSuggestionRecord.id.in_([uuid.UUID(d) for d in row.depends_on]),
                    )
                )
            )
            if pending:
                raise _blocked([_qualified(p) for p in pending])
            _refuse_out_of_date(db, warehouse, row)
            found = removals.cascade(db, warehouse, row.object_type, row.object_id, row.table_id)
            if found is None:
                raise ApiError(
                    409,
                    "suggestion_stale",
                    "It is no longer in the model: reject this suggestion, or generate again.",
                )
            rules = editing_rules(lambda: at)
            removals.apply(db, rules, user, workspace_id, found, at, self._downstream)
            _recompute_conformed(db, warehouse)
            db.delete(row)
            db.flush()
        return True

    def reject(
        self, user: User, workspace_id: uuid.UUID, suggestion_id: uuid.UUID
    ) -> list[uuid.UUID]:
        """Delete one suggestion and every pending one that needs it (owners and editors):
        the ids removed. Nothing is remembered. 404 ``not_found``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db, db.begin():
            warehouse, row = self._row(db, workspace_id, suggestion_id)
            rows = list(
                db.scalars(
                    sa.select(DwSuggestionRecord).where(
                        DwSuggestionRecord.data_warehouse_id == warehouse.id,
                        DwSuggestionRecord.layer == row.layer,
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
                sa.delete(DwSuggestionRecord).where(
                    DwSuggestionRecord.id.in_([uuid.UUID(g) for g in gone])
                )
            )
            now = self._clock()
            for rejected in (r for r in rows if str(r.id) in gone):
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    entity_type=rejected.object_type,
                    entity_id=rejected.object_id or rejected.table_id,
                    action="reject",
                    object_name=audit_names.suggested_name(
                        warehouse, rejected.layer, rejected.table_name, rejected.column_name
                    ),
                    old=audit_names.plain_values(rejected.base_values),
                    new=audit_names.plain_values(rejected.payload),
                    at=now,
                    via="ai",
                )
            return [r.id for r in rows if str(r.id) in gone]

    def _row(
        self, db: Session, workspace_id: uuid.UUID, suggestion_id: uuid.UUID
    ) -> tuple[DataWarehouseRecord, DwSuggestionRecord]:
        warehouse = self._warehouse(db, workspace_id)
        if warehouse is None:
            raise _not_found()
        row = db.scalars(
            sa.select(DwSuggestionRecord)
            .where(
                DwSuggestionRecord.id == suggestion_id,
                DwSuggestionRecord.data_warehouse_id == warehouse.id,
            )
            .with_for_update()
        ).first()
        if row is None:
            raise _not_found()
        return warehouse, row


def _refuse_out_of_date(
    db: Session, warehouse: DataWarehouseRecord, row: DwSuggestionRecord
) -> None:
    """409 ``suggestion_stale`` when the row no longer applies, as the tab shows it."""
    pending = list(
        db.scalars(
            sa.select(DwSuggestionRecord).where(
                DwSuggestionRecord.data_warehouse_id == warehouse.id,
                DwSuggestionRecord.layer == row.layer,
            )
        )
    )
    reason = _Now(db, warehouse, [row], pending).out_of_date(row)
    if reason is not None:
        raise ApiError(
            409, "suggestion_stale", f"{reason} Reject this suggestion, or generate again."
        )


_FIELD_WORDS = {
    "data_type": "type",
    "is_nullable": "nullable flag",
    "is_aggregate": "aggregate flag",
    "references_table_id": "reference",
    "scd_type": "SCD type",
    "scd_type_override": "SCD type override",
}


def _you_edited(fields: Sequence[str]) -> str:
    words = [_FIELD_WORDS.get(f, f.replace("_", " ")) for f in fields]
    listed = words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"
    return f"You edited the {listed} after the last run"


class _Now:
    """The parts of the Core and Mart model a request's ``rows`` are about, as they are now,
    read once (at most four queries): what Out of date and the ⚠ of a hand edit are checked
    against. Only what the checks need is read: the rows' tables and the tables they
    reference, the tables holding a name they take (and the date dimension, for its row), and
    the columns and indexes of the tables whose columns or indexes they change. ``pending``
    are the Layer's waiting rows: a name one of them renames or removes is free, and a table
    one of them creates may be referenced."""

    def __init__(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        rows: Sequence[DwSuggestionRecord],
        pending: Sequence[DwSuggestionRecord],
    ) -> None:
        ids: set[uuid.UUID] = set()
        names: set[str] = set()
        for r in rows:
            ids.add(r.table_id)
            specs = [r.payload, *(r.payload.get("columns") or []), r.base_values or {}]
            ids |= {
                uuid.UUID(str(s["references_table_id"]))
                for s in specs
                if isinstance(s, Mapping) and s.get("references_table_id")
            }
            if r.kind == "table" or (r.object_type == TABLE and "name" in r.payload):
                names.add(str(r.payload["name"]).lower())
        wanted = [DwTableRecord.id.in_(ids), sa.func.lower(DwTableRecord.name).in_(names)]
        if any(r.kind == "date" for r in rows):
            wanted.append(DwTableRecord.kind == "generated")
        self.tables: dict[uuid.UUID, DwTableRecord] = {
            t.id: t
            for t in db.scalars(
                sa.select(DwTableRecord).where(
                    DwTableRecord.data_warehouse_id == warehouse.id,
                    DwTableRecord.layer.in_(MODEL_LAYERS),
                    sa.or_(*wanted),
                )
            )
        }
        with_columns = [r.table_id for r in rows if r.object_type in (COLUMN, INDEX)]
        with_indexes = [r.table_id for r in rows if r.object_type == INDEX]
        self.columns: dict[uuid.UUID, DwColumnRecord] = {}
        self.indexes: dict[uuid.UUID, DwIndexRecord] = {}
        self.index_columns: dict[uuid.UUID, list[uuid.UUID]] = {}
        if with_columns:
            for c in db.scalars(
                sa.select(DwColumnRecord).where(DwColumnRecord.table_id.in_(with_columns))
            ):
                self.columns[c.id] = c
        if with_indexes:
            for i in db.scalars(
                sa.select(DwIndexRecord).where(DwIndexRecord.table_id.in_(with_indexes))
            ):
                self.indexes[i.id] = i
                self.index_columns[i.id] = []
        if self.indexes:
            for index_id, column_id in db.execute(
                sa.select(DwIndexColumnRecord.index_id, DwIndexColumnRecord.column_id)
                .where(DwIndexColumnRecord.index_id.in_(list(self.indexes)))
                .order_by(DwIndexColumnRecord.index_id, DwIndexColumnRecord.position)
            ):
                self.index_columns[index_id].append(column_id)
        self._freed = {
            r.object_id
            for r in pending
            if r.kind == "remove" or (r.kind in ("change", "conflict") and "name" in r.payload)
        }
        self._new = {r.table_id for r in pending if r.kind in ("table", "date")}

    def live(self, table_id: uuid.UUID) -> DwTableRecord | None:
        table = self.tables.get(table_id)
        return table if table is not None and table.status != DELETED else None

    def _table_gone(self, table_id: uuid.UUID) -> str | None:
        table = self.tables.get(table_id)
        if table is None:
            return "The table is no longer in the model."
        if table.status == DELETED:
            return f"The table {table.layer}.{table.name} was deleted."
        return None

    def _taken(
        self, name: Any, *, layer: str, table_id: uuid.UUID | None, own: uuid.UUID | None
    ) -> str | None:
        """Another live table of the Layer (``table_id`` None) or column of the table holds
        the name, and no waiting row renames or removes it."""
        wanted = str(name).lower()
        holders: list[DwTableRecord | DwColumnRecord] = (
            [t for t in self.tables.values() if t.layer == layer and t.status != DELETED]
            if table_id is None
            else [c for c in self.columns.values() if c.table_id == table_id]
        )
        for holder in holders:
            if holder.id != own and holder.id not in self._freed and holder.name.lower() == wanted:
                return f"The name {name} is now taken."
        return None

    def _reference_gone(self, specs: Sequence[Mapping[str, Any]]) -> str | None:
        for spec in specs:
            value = spec.get("references_table_id")
            if not value:
                continue
            target = uuid.UUID(str(value))
            if self.live(target) is None and target not in self._new:
                return "The table it references is no longer in the model."
        return None

    def out_of_date(self, row: DwSuggestionRecord) -> str | None:
        """Why the row no longer applies, or None."""
        payload = row.payload
        layer = _object_layer(row)
        if row.kind == "date":
            if any(
                t.kind == "generated" and t.layer == layer and t.status != DELETED
                for t in self.tables.values()
            ):
                return "The date dimension is already in the model."
            return None
        if row.kind == "table":
            return self._taken(
                payload["name"], layer=layer, table_id=None, own=None
            ) or self._reference_gone(payload.get("columns") or [])
        if row.kind == "column":
            return (
                self._table_gone(row.table_id)
                or self._taken(payload["name"], layer=layer, table_id=row.table_id, own=None)
                or self._reference_gone([payload])
            )
        if row.kind == "index":
            gone = self._table_gone(row.table_id)
            if gone:
                return gone
            refs = payload.get("columns") or []
            ids = [uuid.UUID(str(c["id"])) for c in refs if c.get("id")]
            for i in ids:
                column = self.columns.get(i)
                if column is None or column.table_id != row.table_id:
                    return "A column it uses is no longer in the model."
            if len(ids) == len(refs) and any(
                index.table_id == row.table_id and self.index_columns.get(index.id) == ids
                for index in self.indexes.values()
            ):
                return "The table already has this index."
            return None
        if row.kind == "remove":
            if row.object_type == TABLE:
                return self._table_gone(row.table_id)
            gone = self._table_gone(row.table_id)
            if gone:
                return gone
            if row.object_type == COLUMN and row.object_id not in self.columns:
                return "The column is no longer in the model."
            if row.object_type == INDEX and row.object_id not in self.indexes:
                return "The index is no longer in the model."
            return None
        return self._changed(row)

    def _changed(self, row: DwSuggestionRecord) -> str | None:
        """A change (a rename included) whose object is gone, changed since, or whose new
        name is now taken."""
        what = "table" if row.object_type == TABLE else "column"
        gone = self._table_gone(row.table_id)
        if gone:
            return gone
        record: DwTableRecord | DwColumnRecord | None = (
            self.tables.get(row.table_id)
            if row.object_type == TABLE
            else self.columns.get(row.object_id)  # type: ignore[arg-type]
        )
        if record is None:
            return f"The {what} is no longer in the model."
        base = row.base_values or {}
        if "name" in base and record.name != base["name"]:
            if record.name == row.payload.get("name"):
                return f"It is already named {record.name}."
            return f"You changed this {what} after the run (renamed it to {record.name})."
        if any(_plain(getattr(record, f, None)) != v for f, v in base.items()):
            return f"You changed this {what} after the run."
        if "name" in row.payload:
            taken = self._taken(
                row.payload["name"],
                layer=row.layer,
                table_id=None if row.object_type == TABLE else row.table_id,
                own=record.id,
            )
            if taken:
                return taken
        if "references_table_id" in row.payload:
            return self._reference_gone([row.payload])
        return None

    def overwrites(self, row: DwSuggestionRecord) -> str | None:
        """What accepting overwrites, as generation tells a conflict (``_split``): every
        field of an object made by hand, or a field a member edited."""
        record: DwTableRecord | DwColumnRecord | DwIndexRecord | None
        if row.kind == "remove" and row.object_type == INDEX:
            record = self.indexes.get(row.object_id)  # type: ignore[arg-type]
        elif row.kind in ("change", "conflict", "remove"):
            record = (
                self.tables.get(row.table_id)
                if row.object_type == TABLE
                else self.columns.get(row.object_id)  # type: ignore[arg-type]
            )
        else:
            return None
        if record is None:
            return None
        if row.kind == "remove":
            if record.generation_key is None:
                return "Made by hand; removing it discards it"
            if record.edited_fields:
                return "You edited it by hand after the last run; removing it discards those edits"
            return None
        if record.generation_key is None:
            return "Made by hand"
        edited = [f for f in row.payload if f not in DERIVED and f in record.edited_fields]
        return _you_edited(edited) if edited else None


def _object_layer(row: DwSuggestionRecord) -> str:
    return str(row.payload.get("layer") or row.layer) if row.operation == "create" else row.layer


def _qualified(row: DwSuggestionRecord) -> str:
    """How a suggestion is named to the member: ``core.dim_x`` or ``core.dim_x.col``."""
    name = f"{_object_layer(row)}.{row.table_name}"
    return f"{name}.{row.column_name}" if row.kind == "column" else name


def _keeps_flag(table: DwTableRecord) -> bool:
    """A member set this dimension's ``is_conformed`` (by hand, or on a table they made)."""
    return table.generation_key is None or "is_conformed" in table.edited_fields


def _references(db: Session, warehouse: DataWarehouseRecord) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Each dimension's referencing Core and Mart tables, as the model is now."""
    refs: dict[uuid.UUID, set[uuid.UUID]] = {}
    for dimension, table in db.execute(
        sa.select(DwColumnRecord.references_table_id, DwColumnRecord.table_id)
        .join(DwTableRecord, DwTableRecord.id == DwColumnRecord.table_id)
        .where(
            DwTableRecord.data_warehouse_id == warehouse.id,
            DwTableRecord.layer.in_(MODEL_LAYERS),
            DwTableRecord.status != DELETED,
            DwColumnRecord.references_table_id.is_not(None),
        )
    ):
        if dimension != table:
            refs.setdefault(dimension, set()).add(table)
    return refs


def _set_conformed(table: DwTableRecord, value: bool) -> None:
    table.is_conformed = value
    table.generated = {**(table.generated or {}), "is_conformed": value}


def _conform_before(db: Session, warehouse: DataWarehouseRecord, row: DwSuggestionRecord) -> None:
    """A Mart table may reference a Core dimension only once it is conformed: a generated
    Core dimension this row makes referenced by two or more tables becomes conformed first,
    as the planner derived it."""
    if _object_layer(row) != "mart":
        return
    wanted = {row.payload.get("references_table_id")} | {
        c.get("references_table_id") for c in row.payload.get("columns") or []
    }
    refs = _references(db, warehouse)
    for value in wanted - {None}:
        dimension = db.get(DwTableRecord, uuid.UUID(str(value)))
        if (
            dimension is None
            or dimension.layer != "core"
            or dimension.kind != "dimension"
            or dimension.is_conformed
            or _keeps_flag(dimension)
        ):
            continue
        if len(refs.get(dimension.id, set()) | {row.table_id}) >= 2:
            _set_conformed(dimension, True)
    db.flush()


def _recompute_conformed(db: Session, warehouse: DataWarehouseRecord) -> None:
    """After an accept: each generated dimension is conformed when two or more tables
    reference it. A member's flag is kept, and a Core dimension a Mart table references
    stays conformed."""
    refs = _references(db, warehouse)
    mart = set(
        db.scalars(
            sa.select(DwTableRecord.id).where(
                DwTableRecord.data_warehouse_id == warehouse.id,
                DwTableRecord.layer == "mart",
                DwTableRecord.status != DELETED,
            )
        )
    )
    for table in db.scalars(
        sa.select(DwTableRecord).where(
            DwTableRecord.data_warehouse_id == warehouse.id,
            DwTableRecord.layer.in_(MODEL_LAYERS),
            DwTableRecord.kind == "dimension",
            DwTableRecord.status != DELETED,
        )
    ):
        if _keeps_flag(table):
            continue
        referencing = refs.get(table.id, set())
        wanted = len(referencing) >= 2 or (
            table.layer == "core" and table.is_conformed and bool(referencing & mart)
        )
        if wanted != table.is_conformed:
            _set_conformed(table, wanted)
    db.flush()


class _Views:
    """Rows as the Suggested tab shows them: ids resolved to table names."""

    def __init__(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        rows: Sequence[DwSuggestionRecord],
        now: _Now,
    ) -> None:
        self._rows = rows
        self._warehouse = warehouse
        self._now = now
        self._names: dict[str, str] = {}
        self._kinds: dict[uuid.UUID, str] = {}
        self._tables: dict[uuid.UUID, str] = {}
        self._platform = warehouse.target_platform
        for t in now.tables.values():
            if t.status == DELETED:
                continue
            self._names[str(t.id)] = f"{t.layer}.{t.name}"
            self._kinds[t.id] = t.kind
            self._tables[t.id] = t.name
        self._columns: dict[str, str] = {str(i): c.name for i, c in now.columns.items()}
        for r in rows:
            if r.kind in ("table", "date"):
                self._names.setdefault(str(r.table_id), _qualified(r))
        self._pending = {str(r.id) for r in rows}

    def all(self) -> list[DwSuggestion]:
        return [self._view(r) for r in self._rows]

    def _name(self, value: Any) -> Any:
        return self._names.get(str(value), "another table") if value else value

    def _column(self, spec: Mapping[str, Any], *, dawam: bool = False) -> dict[str, Any]:
        lookup = spec.get("lookup") or {}
        return {
            "name": spec["name"],
            "data_type": {k: v for k, v in dict(spec["data_type"]).items() if v is not None},
            "role": spec["role"],
            "additivity": spec.get("additivity"),
            "references": self._name(spec.get("references_table_id")),
            "role_name": spec.get("role_name"),
            "lookup": list(lookup.get("nk_inputs") or []),
            "as_of": lookup.get("as_of_input"),
            "dawam": dawam,
        }

    def _index(self, table: str, columns: Sequence[str], why: Any) -> dict[str, Any]:
        return {
            "name": index_name(self._platform, table, columns),  # type: ignore[arg-type]
            "columns": list(columns),
            "why": str(why or ""),
        }

    def _dawam_columns(self, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        rules = _rules(self._warehouse)
        kind = payload["kind"]
        out: list[dict[str, Any]] = []
        key = key_name(payload["name"], kind, self._warehouse.target_platform)
        if key is not None:
            spec = {"name": key, "data_type": {"type": "bigint"}, "role": "sk"}
            out.append(self._column(spec, dawam=True))
        history = payload.get("scd_type") == 2 or any(
            c.get("scd_type_override") == 2 for c in payload.get("columns") or []
        )
        if kind == "dimension" and history:
            out += [
                self._column({"name": n, "data_type": t, "role": n}, dawam=True)
                for n, t, _ in _HOUSEKEEPING
            ]
        out += [
            self._column({"name": n, "data_type": t, "role": "audit"}, dawam=True)
            for n, t, _ in audit_columns(rules)
        ]
        return out

    def _view(self, row: DwSuggestionRecord) -> DwSuggestion:
        payload = row.payload
        flags = list(payload.get("review_flags") or [])
        table: dict[str, Any] | None = None
        column: dict[str, Any] | None = None
        index: dict[str, Any] | None = None
        changes: list[dict[str, Any]] = []
        removal: dict[str, Any] | None = None
        exists = row.table_id in self._kinds
        table_kind = self._kinds.get(row.table_id, "dimension")
        if row.kind == "date":
            table_kind = "generated"
            table = {
                "kind": "generated",
                "name": generated_table_name(_rules(self._warehouse), "date"),
                "description": "The built-in date dimension; DAWAM fills it.",
                "grain": None,
                "fact_type": None,
                "scd_type": None,
                "is_aggregate": False,
                "columns": [],
            }
        elif row.kind == "table":
            table_kind = payload["kind"]
            specs = payload.get("columns") or []
            columns = [self._column(c) for c in specs]
            flags.extend(
                {"code": flag["code"], "message": f"{spec['name']}: {flag['message']}"}
                for spec in specs
                for flag in spec.get("review_flags") or []
            )
            dawam = self._dawam_columns(payload)
            keys = [c for c in dawam if c["role"] == "sk"]
            table = {
                "kind": payload["kind"],
                "name": payload["name"],
                "description": payload.get("description") or "",
                "grain": payload.get("grain"),
                "fact_type": payload.get("fact_type"),
                "scd_type": payload.get("scd_type"),
                "is_aggregate": bool(payload.get("is_aggregate")),
                "columns": keys + columns + [c for c in dawam if c["role"] != "sk"],
                "indexes": [
                    self._index(payload["name"], i["columns"], i.get("why"))
                    for i in payload.get("indexes") or []
                ],
            }
        elif row.kind == "remove":
            removal = {
                "reason": str(payload.get("reason") or ""),
                "also_removes": list(payload.get("also_removes") or []),
            }
            if row.object_type == INDEX:
                index = self._index(
                    self._tables.get(row.table_id, row.table_name),
                    list(payload.get("columns") or []),
                    "",
                )
        elif row.kind == "column":
            column = self._column(payload)
        elif row.kind == "index":
            names = [
                self._columns.get(str(c["id"]), "a column no longer there")
                if c.get("id")
                else str(c["name"])
                for c in payload.get("columns") or []
            ]
            index = self._index(
                self._tables.get(row.table_id, row.table_name), names, payload.get("why")
            )
        else:
            base = row.base_values or {}
            for name, value in payload.items():
                if name in DERIVED:
                    continue
                current, suggested = base.get(name), value
                if name == "references_table_id":
                    current, suggested = self._name(current), self._name(suggested)
                changes.append({"field": name, "current": current, "suggested": suggested})
        out_of_date = self._now.out_of_date(row)
        return DwSuggestion(
            id=row.id,
            layer=row.layer,
            kind="change" if row.kind == "conflict" else row.kind,  # one stored before #702
            position=row.position,
            table_id=row.table_id,
            object_layer=_object_layer(row),
            table_name=row.table_name,
            table_exists=exists,
            table_kind=table_kind,
            column_name=row.column_name,
            depends_on=[uuid.UUID(d) for d in row.depends_on if d in self._pending],
            table=table,
            column=column,
            index=index,
            changes=changes,
            removal=removal,
            job_id=row.job_id,
            created_at=row.created_at,
            out_of_date=out_of_date,
            overwrites=None if out_of_date else self._now.overwrites(row),
            column_id=row.object_id if row.object_type == COLUMN and row.kind != "column" else None,
            review_flags=flags,
        )
