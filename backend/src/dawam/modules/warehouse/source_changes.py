"""Source changes: what a new Snapshot changed, waiting to be taken into Staging (spec §6.7,
§6.10, stories 52a, 86, 86a).

A new Snapshot never changes Staging by itself. ``list_changes`` compares one Source
System's latest Source Schema with its Staging Tables and lists one row per difference:
a new table or column, a removed table or column, a changed type or nullability, and a
renamed table or column (a rename confirmed on the Source schema: the source object, the
same identity, now has another name than the one its Staging object was staged from; a
user's edit of the load SQL is never taken for one). The rows are stored per Source System and
Snapshot; a newer Snapshot replaces the ones still waiting. A type change
on a hashed PII column is no row (the hashed type stays), and keys, defaults, column order
and descriptions are not compared.

Each row is accepted or rejected in Staging > Mappings > Source changes only. Accepting
applies it in Staging and, in the same transaction, everything it reaches in Core, Mart and
the KPIs through the ``Downstream`` port (a removal deletes direct copies up the chain). What
a row reaches is never stored: ``impact`` computes it from the model as it is now, and
accepting computes it again, after checking each row against the source as it is then (a
removed column that came back, or was renamed, is listed again instead of deleted).
Rejecting keeps Staging as it is (a renamed object's load SQL is still fixed); the row is
kept as rejected so that listing the same Snapshot again does not bring it back, and the
next Snapshot lists it again if the source still differs.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.notifications import NotificationService
from dawam.modules.sources import (
    RenameService,
    StagingSourceService,
    StagingSystem,
    StagingTable,
    accepted_pii_column_ids,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from . import audit_names, score_trigger
from .downstream import Downstream, DownstreamItem, StructuralChange, type_label
from .lineage_sql import Renames, rename_in_expression
from .model_service import column_removed, editing_rules, table_removed
from .pii_hashing import HASHED_TYPE, hashed_sql, unhashed_sql
from .platforms import SAFE_IDENTIFIER, TargetPlatform
from .service import NamingRules
from .staging_naming import TYPE_FLAGS, NameInput, column_names, needs_placeholder, table_names
from .staging_rows import _quote, _Rows, build_staging, staged_from, write_rows
from .staging_types import translate_type
from .tables import (
    DELETED,
    NAME_MAX_LENGTH,
    ColumnMappingRecord,
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    StagingSourceChangeRecord,
    TableMappingRecord,
)

REMOVALS = ("removed_table", "removed_column")

# The sources module's tables, read by name (never imported): what a row's source object
# is now, and the Snapshot that listed it.
_SYSTEMS = sa.table(
    "source_systems", sa.column("id", sa.Uuid), sa.column("name"), sa.column("code")
)
_SNAPSHOTS = sa.table(
    "snapshots",
    sa.column("id", sa.Uuid),
    sa.column("source_system_id", sa.Uuid),
    sa.column("taken_at", sa.DateTime(timezone=True)),
    sa.column("is_latest", sa.Boolean),
)
_SRC_TABLES = sa.table(
    "src_tables", sa.column("id", sa.Uuid), sa.column("db_schema_id", sa.Uuid), sa.column("status")
)
_SRC_SCHEMAS = sa.table("src_db_schemas", sa.column("id", sa.Uuid), sa.column("name"))
_SRC_COLUMNS = sa.table("src_columns", sa.column("id", sa.Uuid), sa.column("status"))
# What reaches no Layer above Staging (the propagation table's "Nothing" rows): not planned.
STAGING_ONLY = ("new_table", "new_column", "now_not_null")


@dataclass(frozen=True)
class SourceChange:
    id: uuid.UUID
    source_system_id: uuid.UUID
    system_name: str
    system_code: str
    snapshot_id: uuid.UUID
    snapshot_taken_at: datetime
    kind: str
    object_label: str
    before: str | None
    after: str | None
    source_table_id: uuid.UUID
    source_schema: str
    source_column_id: uuid.UUID | None
    dw_table_id: uuid.UUID | None
    dw_column_id: uuid.UUID | None
    reaches: dict[str, int]
    """How many Core and Mart columns and KPIs it reaches (``core``, ``mart``, ``kpi``)."""


def _nullable(value: bool) -> str:
    return "null" if value else "not null"


def _column_text(data_type: Any, nullable: bool) -> str:
    return f"{type_label(data_type)} {_nullable(nullable)}"


def _columns_text(n: int) -> str:
    return f"{n} {'column' if n == 1 else 'columns'}"


def _source_sql(table: StagingTable, column_name: str) -> str:
    return ".".join(_quote(p) for p in (table.db_schema, table.name, column_name))


@dataclass
class _Staged:
    """One Source System's Staging Tables, read once."""

    tables: dict[uuid.UUID, DwTableRecord]
    """By Source Table."""
    soft_deleted: set[uuid.UUID]
    """Source Tables whose Staging Table is in the Deleted list (it holds their place)."""
    columns: dict[uuid.UUID, list[DwColumnRecord]]
    """By Staging Table."""
    mappings: dict[uuid.UUID, ColumnMappingRecord]
    """By staging column."""


def _read_staged(db: Session, warehouse_id: uuid.UUID, source_ids: list[uuid.UUID]) -> _Staged:
    tables: dict[uuid.UUID, DwTableRecord] = {}
    soft_deleted: set[uuid.UUID] = set()
    for table in db.scalars(
        sa.select(DwTableRecord).where(
            DwTableRecord.data_warehouse_id == warehouse_id,
            DwTableRecord.layer == "staging",
            DwTableRecord.source_table_id.in_(source_ids),
        )
    ):
        if table.status == DELETED:
            soft_deleted.add(table.source_table_id)  # type: ignore[arg-type]
        else:
            tables[table.source_table_id] = table  # type: ignore[index]
    columns: dict[uuid.UUID, list[DwColumnRecord]] = {}
    for column in db.scalars(
        sa.select(DwColumnRecord)
        .where(DwColumnRecord.table_id.in_([t.id for t in tables.values()]))
        .order_by(DwColumnRecord.ordinal)
    ):
        columns.setdefault(column.table_id, []).append(column)
    mappings = {
        m.dw_column_id: m
        for m in db.scalars(
            sa.select(ColumnMappingRecord).where(
                ColumnMappingRecord.dw_column_id.in_([c.id for cs in columns.values() for c in cs]),
                ColumnMappingRecord.branch_id.is_(None),
            )
        )
    }
    return _Staged(tables, soft_deleted, columns, mappings)


def _staged_name(staged: DwTableRecord | DwColumnRecord) -> str | None:
    """The source name a Staging Table or column was staged from (``None`` for one staged
    before it was recorded, which ``plan_rows`` records)."""
    return (staged.generated or {}).get("source_name")


def _staging_names(db: Session, warehouse_id: uuid.UUID) -> set[str]:
    """Every Staging Table name of the Data Warehouse (lower case), deleted ones included."""
    return {
        n.lower()
        for n in db.scalars(
            sa.select(DwTableRecord.name).where(
                DwTableRecord.data_warehouse_id == warehouse_id,
                DwTableRecord.layer == "staging",
            )
        )
    }


def _whole_table(record: Any) -> bool:
    """A removed or renamed table's row: it reaches what reads any of the table's columns."""
    return record.kind == "removed_table" or (
        record.kind == "renamed" and record.dw_column_id is None
    )


def _renamed_sql(
    platform: TargetPlatform,
    mapping: ColumnMappingRecord,
    table: StagingTable,
    old: str,
    new: str,
) -> str:
    """The load SQL reading ``new`` instead of ``old``: the generated reference respelled,
    or the name rewritten in a user's own expression (the rest kept as written)."""
    hashed = mapping.mapping_type == "hashed"
    sql = mapping.sql_expression or ""
    if hashed:
        try:
            sql = unhashed_sql(platform, sql)
        except ValueError:
            hashed = False
    if sql == _source_sql(table, old):
        plain = _source_sql(table, new)
    else:
        plain = rename_in_expression(
            sql,
            platform,
            # Only this source table: a same-named one in another schema is not touched.
            Renames({}, {(table.name.lower(), old.lower()): new}, table.db_schema.lower()),
        )
    return hashed_sql(platform, plain) if hashed else plain


def _plain_reference(
    platform: TargetPlatform, table: StagingTable, mapping: ColumnMappingRecord | None
) -> str | None:
    """The source column a load SQL names when it is DAWAM's plain reference to a column of
    ``table`` (direct, or hashed around one); ``None`` for anything a user wrote."""
    sql = _unhashed(platform, mapping)
    prefix = f"{_quote(table.db_schema)}.{_quote(table.name)}."
    if sql is None or not sql.startswith(prefix):
        return None
    return _unquoted(sql[len(prefix) :])


def _plain_table(
    platform: TargetPlatform, schema: str, mapping: ColumnMappingRecord | None
) -> str | None:
    """The source table a load SQL names when it is DAWAM's plain reference to a column of
    a table of ``schema``; ``None`` for anything a user wrote."""
    sql = _unhashed(platform, mapping)
    prefix = f"{_quote(schema)}."
    if sql is None or not sql.startswith(prefix):
        return None
    found = _REFERENCE.fullmatch(sql[len(prefix) :])
    if found is None or _unquoted(found[2]) is None:
        return None
    return _unquoted(found[1])


# ``table.column``, each part bare or double-quoted.
_PART = r'[A-Za-z_][A-Za-z0-9_]*|"(?:[^"]|"")+"'
_REFERENCE = re.compile(rf"({_PART})\.({_PART})")


def _unhashed(platform: TargetPlatform, mapping: ColumnMappingRecord | None) -> str | None:
    """A direct or hashed load SQL without its hashing; ``None`` for any other mapping."""
    if mapping is None or mapping.mapping_type not in ("direct", "hashed"):
        return None
    sql = mapping.sql_expression or ""
    if mapping.mapping_type == "hashed":
        try:
            return unhashed_sql(platform, sql)
        except ValueError:
            return None
    return sql


def _unquoted(part: str) -> str | None:
    """The name one identifier spells as DAWAM writes it; ``None`` for anything else."""
    if SAFE_IDENTIFIER.fullmatch(part):
        return part
    if len(part) > 2 and part[0] == part[-1] == '"' and '"' not in part[1:-1].replace('""', ""):
        name = part[1:-1].replace('""', '"')
        return name if _quote(name) == part else None
    return None


def _retabled_sql(
    platform: TargetPlatform, mapping: ColumnMappingRecord, schema: str, old: str, new: str
) -> str:
    """The load SQL reading the source table ``new`` instead of ``old`` (of ``schema``): the
    generated reference respelled, or the name rewritten in a user's own expression."""
    hashed = mapping.mapping_type == "hashed"
    sql = mapping.sql_expression or ""
    if hashed:
        try:
            sql = unhashed_sql(platform, sql)
        except ValueError:
            hashed = False
    prefix = f"{_quote(schema)}.{_quote(old)}."
    if _plain_table(platform, schema, mapping) == old and sql.startswith(prefix):
        plain = f"{_quote(schema)}.{_quote(new)}.{sql[len(prefix) :]}"
    else:
        plain = rename_in_expression(sql, platform, Renames({old.lower(): new}, {}, schema.lower()))
    return hashed_sql(platform, plain) if hashed else plain


def _renamed_table_name(
    platform: TargetPlatform, system_code: str, table: StagingTable, taken: set[str]
) -> str:
    """The Staging name a renamed source table gets (among the other Staging Tables)."""
    named = table_names(
        platform,
        tables=[
            (
                system_code,
                NameInput(str(table.db_schema_id), table.db_schema),
                NameInput(str(table.id), table.name, table.placeholder_no),
            )
        ],
        taken=taken,
        max_length=NAME_MAX_LENGTH,
    )
    return named[str(table.id)].name


def _renamed_name(
    platform: TargetPlatform, column: Any, siblings: list[DwColumnRecord], own: DwColumnRecord
) -> str:
    """The staging name a renamed source column gets (among its table's other columns)."""
    named = column_names(
        platform,
        columns=[NameInput(str(column.id), column.name, column.placeholder_no)],
        taken={c.name for c in siblings if c.id != own.id},
        max_length=NAME_MAX_LENGTH,
    )
    return named[str(column.id)].name


def plan_rows(
    db: Session,
    warehouse: DataWarehouseRecord,
    system: StagingSystem,
    now: datetime,
    *,
    write: bool = True,
) -> list[dict[str, Any]]:
    """The Source changes of ``system`` (read with its removed objects, placeholders
    assigned): the rows to store, without their ids, Snapshot or status. With ``write``,
    a Staging Table or column staged before its source name was recorded gets it recorded."""
    platform: TargetPlatform = warehouse.target_platform  # type: ignore[assignment]
    rules = NamingRules(**warehouse.naming_rules)
    staged = _read_staged(db, warehouse.id, [t.id for t in system.tables])
    taken = _staging_names(db, warehouse.id)
    rows: list[dict[str, Any]] = []

    def row(kind: str, table: StagingTable, label: str, **values: Any) -> None:
        rows.append(
            {
                "kind": kind,
                "source_table_id": table.id,
                "source_column_id": values.get("source_column_id"),
                "dw_table_id": values.get("dw_table_id"),
                "dw_column_id": values.get("dw_column_id"),
                "object_label": label[:300],
                "before": values.get("before"),
                "after": values.get("after"),
            }
        )

    new_tables: list[StagingTable] = []
    for table in system.tables:
        dw = staged.tables.get(table.id)
        if dw is None:
            if table.status == "present" and table.id not in staged.soft_deleted:
                new_tables.append(table)
            continue
        columns = staged.columns.get(dw.id, [])
        if table.status != "present":
            sourced = [c for c in columns if c.source_column_id]
            row(
                "removed_table",
                table,
                dw.name,
                dw_table_id=dw.id,
                before=_columns_text(len(sourced)),
            )
            continue
        staged_table = _staged_name(dw)
        if staged_table is None:
            # Staged before the name was recorded: the base is the one table its columns'
            # load SQL names, when that SQL is DAWAM's plain reference and no other source
            # table of the schema has that name (the table, the same identity, was renamed).
            # Anything less certain is no rename, and nothing is recorded.
            named_tables = {
                n
                for c in columns
                if (n := _plain_table(platform, table.db_schema, staged.mappings.get(c.id)))
            }
            claimed = {
                t.name
                for t in system.tables
                if t.id != table.id and t.db_schema_id == table.db_schema_id
            }
            if len(named_tables) > 1 or named_tables & claimed:
                staged_table = table.name
            else:
                staged_table = next(iter(named_tables), table.name)
                if write:
                    dw.generated = {**(dw.generated or {}), **staged_from(staged_table)}  # type: ignore[dict-item]
        if staged_table != table.name:
            after = _renamed_table_name(platform, system.code, table, taken - {dw.name.lower()})
            taken.add(after.lower())  # two renames never take the same name
            row("renamed", table, dw.name, dw_table_id=dw.id, before=dw.name, after=after)
        by_source = {c.source_column_id: c for c in columns if c.source_column_id}
        fresh = [c for c in table.columns if c.id not in by_source and c.status == "present"]
        named = column_names(
            platform,
            columns=[NameInput(str(c.id), c.name, c.placeholder_no) for c in fresh],
            taken={c.name for c in columns},
            max_length=NAME_MAX_LENGTH,
        )
        for column in fresh:
            translated = translate_type(platform, column.data_type, engine=system.engine)
            row(
                "new_column",
                table,
                f"{dw.name}.{named[str(column.id)].name}",
                source_column_id=column.id,
                dw_table_id=dw.id,
                after=_column_text(translated.data_type, column.is_nullable),
            )
        for column in table.columns:
            dwc = by_source.get(column.id)
            if dwc is None:
                continue
            label = f"{dw.name}.{dwc.name}"
            ids = {"source_column_id": column.id, "dw_table_id": dw.id, "dw_column_id": dwc.id}
            if column.status != "present":
                row(
                    "removed_column",
                    table,
                    label,
                    before=_column_text(dwc.data_type, dwc.is_nullable),
                    **ids,
                )
                continue
            mapping = staged.mappings.get(dwc.id)
            hashed = mapping is not None and mapping.mapping_type == "hashed"
            staged_name = _staged_name(dwc)
            if staged_name is None:
                # Staged before the name was recorded: the base is the column its load SQL
                # names, when that SQL is still DAWAM's plain reference and that name is gone
                # from the table (the column, the same identity, was renamed); otherwise, a
                # user's own expression, the source's name now.
                named = _plain_reference(platform, table, mapping)
                present = {c.name for c in table.columns if c.status == "present"}
                staged_name = named if named is not None and named not in present else column.name
                if write:
                    dwc.generated = {**(dwc.generated or {}), **staged_from(staged_name)}  # type: ignore[dict-item]
            if staged_name != column.name:
                row(
                    "renamed",
                    table,
                    label,
                    before=dwc.name,
                    after=_renamed_name(platform, column, columns, dwc),
                    **ids,
                )
            translated = translate_type(platform, column.data_type, engine=system.engine)
            # A hashed column keeps char(64) whatever its source type becomes.
            if not hashed and translated.data_type != dwc.data_type:
                row(
                    "retyped",
                    table,
                    label,
                    before=type_label(dwc.data_type),
                    after=type_label(translated.data_type),
                    **ids,
                )
            if column.is_nullable != dwc.is_nullable:
                row(
                    "now_nullable" if column.is_nullable else "now_not_null",
                    table,
                    label,
                    before=_nullable(dwc.is_nullable),
                    after=_nullable(column.is_nullable),
                    **ids,
                )
    if new_tables:
        built, _ = build_staging(
            None,
            warehouse.id,
            platform,
            (rules.load_ts_column, rules.source_system_column),
            [StagingSystem(system.id, system.code, system.engine, new_tables)],
            taken,
            now,
        )
        by_source = {t["source_table_id"]: t["name"] for t in built.tables}
        for table in new_tables:
            row(
                "new_table",
                table,
                by_source[table.id],
                after=_columns_text(sum(1 for c in table.columns if c.status == "present")),
            )
    return rows


class SourceChangesService:
    """Lists, explains, accepts and rejects Source changes. Every member reads them; owners
    and editors decide. ``refresh`` follows a new Snapshot and authorizes nothing."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        downstream: Downstream | None = None,
        notifications: NotificationService | None = None,
        sources: StagingSourceService | None = None,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._downstream = downstream
        self._notifications = notifications or NotificationService(engine, clock=clock)
        self._sources = sources or StagingSourceService(engine)

    # -- listing ------------------------------------------------------------------------

    def refresh(self, workspace_id: uuid.UUID, system_id: uuid.UUID) -> int:
        """List what the Source System's latest Snapshot changed, replacing its rows (a
        newer Snapshot drops the rejected ones too, so they are listed again); the owners
        and editors are told when it lists new rows. Returns how many rows wait. Nothing
        before the Data Warehouse is set up."""
        added = self._refresh(workspace_id, system_id)
        if added is None or not added[1]:
            return 0 if added is None else added[0]
        waiting, new, code = added
        self._notifications.notify(
            self._workspaces.reviewer_ids(workspace_id),
            kind="source_changes",
            message=(
                f"A new Snapshot of {code} lists {new} source "
                f"{'change' if new == 1 else 'changes'} for Staging. Accept or reject them in "
                "Staging > Mappings > Source changes."
            ),
            workspace_id=workspace_id,
            ref_type="staging_source_changes",
            ref_id=system_id,
        )
        return waiting

    def _refresh(
        self, workspace_id: uuid.UUID, system_id: uuid.UUID
    ) -> tuple[int, int, str] | None:
        """(waiting rows, rows not waiting before, System Code), or ``None``."""
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                return None
            db.expunge(warehouse)
        found = self._sources.read(workspace_id, system_id=system_id, include_removed=True)
        with Session(self._engine) as db, db.begin():
            snapshot = db.execute(
                sa.select(_SNAPSHOTS.c.id, _SNAPSHOTS.c.taken_at).where(
                    _SNAPSHOTS.c.source_system_id == system_id, _SNAPSHOTS.c.is_latest
                )
            ).first()
            existing = list(
                db.scalars(
                    sa.select(StagingSourceChangeRecord)
                    .where(
                        StagingSourceChangeRecord.data_warehouse_id == warehouse.id,
                        StagingSourceChangeRecord.source_system_id == system_id,
                    )
                    .with_for_update()
                )
            )
            if not found or snapshot is None:
                for record in existing:
                    db.delete(record)
                score_trigger.touch(db, "warehouse", warehouse.id)
                return None
        system = self._with_placeholders(workspace_id, system_id, found[0])
        now = self._clock()
        with Session(self._engine) as db, db.begin():
            planned = plan_rows(db, warehouse, system, now)
            existing = list(
                db.scalars(
                    sa.select(StagingSourceChangeRecord)
                    .where(
                        StagingSourceChangeRecord.data_warehouse_id == warehouse.id,
                        StagingSourceChangeRecord.source_system_id == system_id,
                    )
                    .with_for_update()
                )
            )
            same = [r for r in existing if r.snapshot_id == snapshot.id]
            rejected = {_key(r) for r in same if r.status == "rejected"}
            known = {_key(r) for r in same if r.status == "waiting"}
            for record in existing:
                if record.snapshot_id != snapshot.id or record.status == "waiting":
                    db.delete(record)
            db.flush()
            waiting = [p for p in planned if _key(p) not in rejected]
            for values in waiting:
                db.add(
                    StagingSourceChangeRecord(
                        data_warehouse_id=warehouse.id,
                        source_system_id=system_id,
                        snapshot_id=snapshot.id,
                        snapshot_taken_at=snapshot.taken_at,
                        status="waiting",
                        created_at=now,
                        **values,
                    )
                )
            new = sum(1 for p in waiting if _key(p) not in known)
            # The Staging check counts the Removed rows waiting: the score follows them.
            score_trigger.touch(db, "warehouse", warehouse.id)
            return len(waiting), new, system.code

    def refresh_stale(self, workspace_id: uuid.UUID) -> None:
        """List again the Source Systems whose waiting rows no longer say what the source
        and Staging are (after Staging changed outside Source changes, e.g. generation).
        Authorizes nothing: the caller has; nobody is notified."""
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                return
            stale = _stale_systems(db, list(self._waiting(db, warehouse.id)))
        for system_id in stale:
            self._refresh(workspace_id, system_id)

    def list_changes(self, user: User, workspace_id: uuid.UUID) -> list[SourceChange]:
        """The rows waiting, by Source System, in the order the source lists them (any
        member). A row whose source object changed since (a rename confirmed on the Source
        schema, say) has its Source System listed again first."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        self.refresh_stale(workspace_id)
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                return []
            return self._views(db, warehouse, list(self._waiting(db, warehouse.id)))

    def _waiting(
        self, db: Session, warehouse_id: uuid.UUID, ids: Sequence[uuid.UUID] | None = None
    ) -> Any:
        query = sa.select(StagingSourceChangeRecord).where(
            StagingSourceChangeRecord.data_warehouse_id == warehouse_id,
            StagingSourceChangeRecord.status == "waiting",
        )
        if ids is not None:
            query = query.where(StagingSourceChangeRecord.id.in_(list(ids)))
        return db.scalars(query.order_by(StagingSourceChangeRecord.created_at))

    def _views(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        records: list[StagingSourceChangeRecord],
    ) -> list[SourceChange]:
        reached = self._reaches(db, warehouse, records)
        systems = {
            r.id: (r.name, r.code)
            for r in db.execute(
                sa.select(_SYSTEMS.c.id, _SYSTEMS.c.name, _SYSTEMS.c.code).where(
                    _SYSTEMS.c.id.in_({r.source_system_id for r in records})
                )
            )
        }
        schemas = dict(
            db.execute(
                sa.select(_SRC_TABLES.c.id, _SRC_SCHEMAS.c.name)
                .join(_SRC_SCHEMAS, _SRC_SCHEMAS.c.id == _SRC_TABLES.c.db_schema_id)
                .where(_SRC_TABLES.c.id.in_({r.source_table_id for r in records}))
            ).all()
        )
        views = [
            SourceChange(
                id=r.id,
                source_system_id=r.source_system_id,
                system_name=systems.get(r.source_system_id, ("", ""))[0],
                system_code=systems.get(r.source_system_id, ("", ""))[1],
                snapshot_id=r.snapshot_id,
                snapshot_taken_at=r.snapshot_taken_at,
                kind=r.kind,
                object_label=r.object_label,
                before=r.before,
                after=r.after,
                source_table_id=r.source_table_id,
                source_schema=schemas.get(r.source_table_id, ""),
                source_column_id=r.source_column_id,
                dw_table_id=r.dw_table_id,
                dw_column_id=r.dw_column_id,
                reaches=reached.get(r.id, _nothing()),
            )
            for r in records
        ]
        return sorted(views, key=lambda v: v.system_code)  # stable: keeps the source's order

    def _reaches(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        records: list[StagingSourceChangeRecord],
    ) -> dict[uuid.UUID, dict[str, int]]:
        """For each row, the Core and Mart objects and the KPIs its impact lists: the same
        ``Downstream`` plan as opening the row, so the count is what Accept does. The
        Source Systems are read once for every row; nothing is written."""
        reached: dict[uuid.UUID, dict[str, int]] = {}
        if self._downstream is None or not records:
            return reached
        # As opening a row explains it: a row the source moved on from, as the source is
        # now (the rows it stands for, planned together).
        by_origin: dict[uuid.UUID, list[StagingSourceChangeRecord]] = {}
        for origin, now in self._as_now_from(db, warehouse.workspace_id, warehouse, records):
            by_origin.setdefault(origin, []).append(now)
        planned = {
            origin: rows
            for origin, rows in by_origin.items()
            if any(r.kind not in STAGING_ONLY for r in rows)
        }
        if not planned:
            return reached
        every = [r for rows in planned.values() for r in rows]
        # Without placeholders, as the impact reads them (a count writes nothing).
        systems = self._sources_of(warehouse.workspace_id, every)
        # Into the session, once: each row's plan then finds its Staging objects there.
        list(
            db.scalars(
                sa.select(DwTableRecord).where(
                    DwTableRecord.id.in_({r.dw_table_id for r in every if r.dw_table_id})
                )
            )
        )
        list(
            db.scalars(
                sa.select(DwColumnRecord).where(
                    DwColumnRecord.id.in_({r.dw_column_id for r in every if r.dw_column_id})
                )
            )
        )
        taken = _staging_names(db, warehouse.id)
        changes = [
            _Plan(db, warehouse, rows, systems, taken=set(taken)).changes
            for rows in planned.values()
        ]
        plans = self._downstream.plan_each(
            db, warehouse.workspace_id, changes, delete_direct_copies=True
        )
        for origin, plan in zip(planned, plans, strict=True):
            reached[origin] = {
                layer: len({(i.object_type, i.object_id) for i in plan.items if i.layer == layer})
                for layer in ("core", "mart", "kpi")
            }
        return reached
        systems = self._sources_of(warehouse.workspace_id, planned)
        # Into the session, once: each row's plan then finds its Staging objects there.
        list(
            db.scalars(
                sa.select(DwTableRecord).where(
                    DwTableRecord.id.in_({r.dw_table_id for r in planned if r.dw_table_id})
                )
            )
        )
        list(
            db.scalars(
                sa.select(DwColumnRecord).where(
                    DwColumnRecord.id.in_({r.dw_column_id for r in planned if r.dw_column_id})
                )
            )
        )
        changes = [_Plan(db, warehouse, [r], systems).changes for r in planned]
        plans = self._downstream.plan_each(
            db, warehouse.workspace_id, changes, delete_direct_copies=True
        )
        for record, plan in zip(planned, plans, strict=True):
            reached[record.id] = {
                layer: len({(i.object_type, i.object_id) for i in plan.items if i.layer == layer})
                for layer in ("core", "mart", "kpi")
            }
        return reached

    # -- impact ------------------------------------------------------------------------

    def impact(
        self, user: User, workspace_id: uuid.UUID, change_ids: Sequence[uuid.UUID]
    ) -> list[DownstreamItem]:
        """What accepting the rows does, by Layer, computed now from the model as it is
        (any member; nothing is written: a row the source moved on from since it was listed
        is explained as the source is now, without listing it again). 404 ``not_found`` for
        a row that is not waiting."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                raise _not_found()
            records = self._load(db, warehouse.id, change_ids)
            records = self._as_now(db, workspace_id, warehouse, records)
            plan = _Plan(db, warehouse, records, self._sources_of(workspace_id, records))
            items = plan.staging_items()
            if self._downstream is not None and plan.changes:
                items += self._downstream.plan(
                    db, workspace_id, plan.changes, delete_direct_copies=True
                ).items
            return items

    # -- deciding ----------------------------------------------------------------------

    def accept(self, user: User, workspace_id: uuid.UUID, change_ids: Sequence[uuid.UUID]) -> int:
        """Accept the rows (owners and editors): apply each in Staging and, in the same
        transaction, what it reaches in Core, Mart and the KPIs, computed now. Returns how
        many were accepted. 404 ``not_found`` for a row that is not waiting. A row the
        source moved on from since it was listed is listed again, not applied."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        change_ids = self._current(workspace_id, change_ids)
        if not change_ids:
            return 0
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                raise _not_found()
            records = self._load(db, warehouse.id, change_ids)
        systems = self._sources_of(workspace_id, records, placeholders=True)
        with Session(self._engine) as db, db.begin():
            warehouse = _warehouse(db, workspace_id)
            assert warehouse is not None
            records = self._load(db, warehouse.id, change_ids, lock=True)
            now = self._clock()
            plan = _Plan(db, warehouse, records, systems)
            plan.rename_tables(user, workspace_id, now)
            if self._downstream is not None and plan.changes:
                self._downstream.apply(
                    db, user, workspace_id, plan.changes, at=now, delete_direct_copies=True
                )
            plan.apply(user, workspace_id, now, self._clock)
            score_trigger.touch(db, "warehouse", warehouse.id)
            gone = {r.dw_table_id for r in records if r.kind == "removed_table"}
            # A deleted column took its rows with it; a removed table's other rows go too.
            db.execute(
                sa.delete(StagingSourceChangeRecord)
                .where(
                    sa.or_(
                        StagingSourceChangeRecord.id.in_([r.id for r in records]),
                        StagingSourceChangeRecord.dw_table_id.in_(gone),
                    )
                )
                .execution_options(synchronize_session=False)
            )
            return len(records)

    def reject(self, user: User, workspace_id: uuid.UUID, change_ids: Sequence[uuid.UUID]) -> int:
        """Reject the rows (owners and editors): Staging stays as it is, except that a
        renamed table's or column's load SQL is fixed to read the new source name. 404 ``not_found``
        for a row that is not waiting."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                raise _not_found()
            records = self._load(db, warehouse.id, change_ids)
        renamed = [r for r in records if r.kind == "renamed"]
        systems = self._sources_of(workspace_id, renamed) if renamed else {}
        with Session(self._engine) as db, db.begin():
            warehouse = _warehouse(db, workspace_id)
            assert warehouse is not None
            records = self._load(db, warehouse.id, change_ids, lock=True)
            now = self._clock()
            plan = _Plan(db, warehouse, [r for r in records if r.kind == "renamed"], systems)
            plan.action = None
            plan.fix_load_sql(user, workspace_id, now)
            staging = warehouse.layer_physical_schemas.get("staging") or "staging"
            for record in records:
                record.status = "rejected"
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    entity_type="staging_source_change",
                    entity_id=record.id,
                    action="reject",
                    object_name=f"{staging}.{record.object_label}",
                    old=None,
                    new={"change": record.kind.replace("_", " ")},
                    at=now,
                )
            score_trigger.touch(db, "warehouse", warehouse.id)
            return len(records)

    def mark_rename(
        self,
        user: User,
        workspace_id: uuid.UUID,
        change_id: uuid.UUID,
        new_change_id: uuid.UUID,
    ) -> None:
        """A Removed column row is a rename of a New column row of the same table, or a
        Removed table row of a New table row of the same Source System and schema: confirm
        the rename on the Source schema (as confirming a rename candidate does), then list
        the Source System again, so the two rows become one Renamed row. 422
        ``invalid_rename`` for any other pair; 404 ``not_found``."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        if change_id == new_change_id:
            raise _invalid_rename()
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                raise _not_found()
            removed, added = self._load(db, warehouse.id, [change_id, new_change_id])
            schemas = dict(
                db.execute(
                    sa.select(_SRC_TABLES.c.id, _SRC_TABLES.c.db_schema_id).where(
                        _SRC_TABLES.c.id.in_([removed.source_table_id, added.source_table_id])
                    )
                ).all()
            )
        if (removed.kind, added.kind) == ("removed_column", "new_column"):
            if (
                removed.source_table_id != added.source_table_id
                or removed.source_column_id is None
                or added.source_column_id is None
            ):
                raise _invalid_rename()
            object_type = "column"
            pair = (removed.source_column_id, added.source_column_id)
        elif (removed.kind, added.kind) == ("removed_table", "new_table"):
            if removed.source_system_id != added.source_system_id or schemas.get(
                removed.source_table_id
            ) != schemas.get(added.source_table_id):
                raise _invalid_rename()
            object_type = "table"
            pair = (removed.source_table_id, added.source_table_id)
        else:
            raise _invalid_rename()
        RenameService(self._engine, workspaces=self._workspaces, clock=self._clock).merge(
            user,
            workspace_id,
            removed.source_system_id,
            object_type=object_type,
            removed_id=pair[0],
            added_id=pair[1],
        )
        self._refresh(workspace_id, removed.source_system_id)

    # -- helpers -----------------------------------------------------------------------

    def _as_now(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        warehouse: DataWarehouseRecord,
        records: list[StagingSourceChangeRecord],
    ) -> list[StagingSourceChangeRecord]:
        """``records`` as the source is now, without writing anything: a row of a Source
        System the source moved on from is replaced by unsaved rows planned again for the
        same object (none when nothing differs any more). The session is never committed."""
        return [now for _, now in self._as_now_from(db, workspace_id, warehouse, records)]

    def _as_now_from(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        warehouse: DataWarehouseRecord,
        records: list[StagingSourceChangeRecord],
    ) -> list[tuple[uuid.UUID, StagingSourceChangeRecord]]:
        """``_as_now``, each row with the id of the listed row it stands for."""
        stale = set(_stale_systems(db, records))
        if not stale:
            return [(r.id, r) for r in records]
        planned: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for system_id in stale:
            found = self._sources.read(workspace_id, system_id=system_id, include_removed=True)
            if found:
                planned[system_id] = plan_rows(db, warehouse, found[0], self._clock(), write=False)
        now: list[tuple[uuid.UUID, StagingSourceChangeRecord]] = []
        for record in records:
            if record.source_system_id not in stale:
                now.append((record.id, record))
                continue
            rows = planned.get(record.source_system_id, [])
            same = [p for p in rows if _key(p) == _key(record)] or [
                p
                for p in rows
                if (p["source_table_id"], p["source_column_id"])
                == (record.source_table_id, record.source_column_id)
            ]
            now.extend(
                (
                    record.id,
                    StagingSourceChangeRecord(
                        id=record.id if i == 0 else uuid.uuid4(),
                        data_warehouse_id=warehouse.id,
                        source_system_id=record.source_system_id,
                        snapshot_id=record.snapshot_id,
                        snapshot_taken_at=record.snapshot_taken_at,
                        status="waiting",
                        created_at=record.created_at,
                        **values,
                    ),
                )
                for i, values in enumerate(same)
            )
        return now

    def _current(self, workspace_id: uuid.UUID, change_ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
        """``change_ids`` checked against the source as it is now: when the source moved on
        from a row since it was listed (a removed column back, a rename confirmed), its Source
        System is listed again and the row stands for its new self, or for nothing (the row
        is left out). 404 ``not_found`` for a row that is not waiting."""
        with Session(self._engine) as db:
            warehouse = _warehouse(db, workspace_id)
            if warehouse is None:
                raise _not_found()
            records = self._load(db, warehouse.id, change_ids)
            stale = _stale_systems(db, records)
            if not stale:
                return [r.id for r in records]
            keys = [(r.id, r.source_system_id, _key(r)) for r in records]
        for system_id in stale:
            self._refresh(workspace_id, system_id)
        with Session(self._engine) as db:
            waiting = {_key(r): r.id for r in self._waiting(db, warehouse.id)}
        return [
            record_id if system_id not in stale else waiting[key]
            for record_id, system_id, key in keys
            if system_id not in stale or key in waiting
        ]

    def _load(
        self,
        db: Session,
        warehouse_id: uuid.UUID,
        change_ids: Sequence[uuid.UUID],
        *,
        lock: bool = False,
    ) -> list[StagingSourceChangeRecord]:
        wanted = list(dict.fromkeys(change_ids))
        query = sa.select(StagingSourceChangeRecord).where(
            StagingSourceChangeRecord.data_warehouse_id == warehouse_id,
            StagingSourceChangeRecord.status == "waiting",
            StagingSourceChangeRecord.id.in_(wanted),
        )
        if lock:
            query = query.with_for_update()
        found = {r.id: r for r in db.scalars(query)}
        if not wanted or len(found) != len(wanted):
            raise _not_found()
        return [found[i] for i in wanted]

    def _sources_of(
        self,
        workspace_id: uuid.UUID,
        records: Sequence[StagingSourceChangeRecord],
        *,
        placeholders: bool = False,
    ) -> dict[uuid.UUID, StagingSystem]:
        """The Source Systems of ``records`` as they are now (with removed objects); a
        removal needs nothing of the source, so it reads none."""
        systems: dict[uuid.UUID, StagingSystem] = {}
        needed = (r.source_system_id for r in records if r.kind not in REMOVALS)
        for system_id in dict.fromkeys(needed):
            found = self._sources.read(workspace_id, system_id=system_id, include_removed=True)
            if found:
                system = found[0]
                if placeholders:
                    system = self._with_placeholders(workspace_id, system_id, system)
                systems[system_id] = system
        return systems

    def _with_placeholders(
        self, workspace_id: uuid.UUID, system_id: uuid.UUID, system: StagingSystem
    ) -> StagingSystem:
        """``system`` with placeholder numbers given to the non-Latin names it may stage."""
        present = [t for t in system.tables if t.status == "present"]
        tables = [t.id for t in present if t.placeholder_no is None and needs_placeholder(t.name)]
        columns = [
            c.id
            for t in present
            for c in t.columns
            if c.status == "present" and c.placeholder_no is None and needs_placeholder(c.name)
        ]
        if not tables and not columns:
            return system
        self._sources.assign_placeholders(workspace_id, tables=tables, columns=columns)
        return self._sources.read(workspace_id, system_id=system_id, include_removed=True)[0]


def _key(row: Any) -> tuple[str, Any, Any]:
    if isinstance(row, dict):
        return (row["kind"], row["source_table_id"], row["source_column_id"])
    return (row.kind, row.source_table_id, row.source_column_id)


def _invalid_rename() -> ApiError:
    return ApiError(
        422,
        "invalid_rename",
        "Mark a removed column as renamed to a new column of the same table, or a removed "
        "table as renamed to a new table of the same schema.",
    )


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Source change not found: it was decided or replaced.")


def _warehouse(db: Session, workspace_id: uuid.UUID) -> DataWarehouseRecord | None:
    return db.scalars(
        sa.select(DataWarehouseRecord).where(DataWarehouseRecord.workspace_id == workspace_id)
    ).first()


def _stale_systems(db: Session, records: list[StagingSourceChangeRecord]) -> list[uuid.UUID]:
    """The Source Systems with a waiting row that no longer says what the source and
    Staging are: its source object is gone or back, its Staging Table was deleted, or what
    it would add is in Staging already (Staging generation, or any other path that changes
    Staging outside Source changes, made it)."""
    if not records:
        return []
    tables = dict(
        db.execute(
            sa.select(_SRC_TABLES.c.id, _SRC_TABLES.c.status).where(
                _SRC_TABLES.c.id.in_({r.source_table_id for r in records})
            )
        ).all()
    )
    columns = dict(
        db.execute(
            sa.select(_SRC_COLUMNS.c.id, _SRC_COLUMNS.c.status).where(
                _SRC_COLUMNS.c.id.in_({r.source_column_id for r in records if r.source_column_id})
            )
        ).all()
    )
    deleted = set(
        db.scalars(
            sa.select(DwTableRecord.id).where(
                DwTableRecord.id.in_({r.dw_table_id for r in records if r.dw_table_id}),
                DwTableRecord.status == DELETED,
            )
        )
    )
    staged_tables = set(
        db.scalars(
            sa.select(DwTableRecord.source_table_id).where(
                DwTableRecord.layer == "staging",
                DwTableRecord.source_table_id.in_(
                    {r.source_table_id for r in records if r.kind == "new_table"}
                ),
            )
        )
    )
    staged_columns = set(
        db.scalars(
            sa.select(DwColumnRecord.source_column_id).where(
                DwColumnRecord.source_column_id.in_(
                    {r.source_column_id for r in records if r.kind == "new_column"}
                )
            )
        )
    )
    stale: dict[uuid.UUID, None] = {}
    for r in records:
        if r.source_table_id in staged_tables and r.kind == "new_table":
            stale[r.source_system_id] = None
            continue
        if r.source_column_id in staged_columns and r.kind == "new_column":
            stale[r.source_system_id] = None
            continue
        status = (
            columns.get(r.source_column_id)
            if r.source_column_id is not None
            else tables.get(r.source_table_id)
        )
        removal = r.kind in REMOVALS
        if (
            status is None
            or (removal and status == "present")
            or (not removal and status != "present")
            or r.dw_table_id in deleted
        ):
            stale[r.source_system_id] = None
    return list(stale)


def _nothing() -> dict[str, int]:
    return {"core": 0, "mart": 0, "kpi": 0}


def waiting_removals(db: Session, warehouse_id: uuid.UUID) -> set[uuid.UUID]:
    """The Staging Tables and columns whose Removed row waits in Source changes."""
    found: set[uuid.UUID] = set()
    for kind, table_id, column_id in db.execute(
        sa.select(
            StagingSourceChangeRecord.kind,
            StagingSourceChangeRecord.dw_table_id,
            StagingSourceChangeRecord.dw_column_id,
        ).where(
            StagingSourceChangeRecord.data_warehouse_id == warehouse_id,
            StagingSourceChangeRecord.status == "waiting",
            StagingSourceChangeRecord.kind.in_(REMOVALS),
        )
    ):
        found.add(column_id if kind == "removed_column" else table_id)
    return found


class _Plan:
    """What accepting rows does in Staging, from the source and Staging as they are now,
    and the structural changes the ``Downstream`` port follows up the chain."""

    def __init__(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        records: Sequence[StagingSourceChangeRecord],
        systems: dict[uuid.UUID, StagingSystem],
        *,
        taken: set[str] | None = None,
    ) -> None:
        self.db = db
        self.warehouse = warehouse
        self.action: str | None = "accept"
        """The audit entries' kind of change: what accepting rows changes is listed as
        accepted; the load SQL a reject fixes is not listed."""
        self.platform: TargetPlatform = warehouse.target_platform  # type: ignore[assignment]
        self.records = list(records)
        self.systems = systems
        self.source_tables = {t.id: (s, t) for s in systems.values() for t in s.tables}
        self.source_columns = {
            c.id: (t, c) for s in systems.values() for t in s.tables for c in t.columns
        }
        adds = any(r.kind in ("new_table", "new_column") for r in records)
        self.pii = accepted_pii_column_ids(db, warehouse.workspace_id) if adds else set()
        self.changes: list[StructuralChange] = []
        self.taken: set[str] | None = taken
        """Staging Table names (given, or read at the first table rename), with those
        planned."""
        self.steps: list[tuple[StagingSourceChangeRecord, dict[str, Any]]] = []
        for record in self.records:
            step = self._step(record)
            if step is not None:
                self.steps.append((record, step))

    def _column(self, record: StagingSourceChangeRecord) -> tuple[DwTableRecord, DwColumnRecord]:
        column = self.db.get(DwColumnRecord, record.dw_column_id)
        table = self.db.get(DwTableRecord, record.dw_table_id)
        assert column is not None and table is not None  # the row goes with them
        return table, column

    def _step(self, record: StagingSourceChangeRecord) -> dict[str, Any] | None:
        """What the row sets in Staging (``None``: nothing, the source moved on)."""
        kind = record.kind
        if kind == "new_table":
            found = self.source_tables.get(record.source_table_id)
            if found is None or found[1].status != "present":
                return None
            if self.db.scalar(
                sa.select(DwTableRecord.id).where(
                    DwTableRecord.data_warehouse_id == self.warehouse.id,
                    DwTableRecord.layer == "staging",
                    DwTableRecord.source_table_id == record.source_table_id,
                )
            ):
                return None  # staged in the meantime: never a second table
            return {"table": found[1], "system": found[0]}
        if kind == "removed_table":
            table = self.db.get(DwTableRecord, record.dw_table_id)
            if table is None or table.status == DELETED:
                return None
            self.changes.append(table_removed(table))
            return {"table": table}
        if kind == "new_column":
            found = self.source_columns.get(record.source_column_id)  # type: ignore[arg-type]
            table = self.db.get(DwTableRecord, record.dw_table_id)
            if found is None or found[1].status != "present" or table is None:
                return None
            return {"table": table, "source_table": found[0], "source": found[1]}
        if _whole_table(record):
            return self._table_rename(record)
        table, column = self._column(record)
        if kind == "removed_column":
            self.changes.append(column_removed(table, column))
            return {"table": table, "column": column}
        found = self.source_columns.get(record.source_column_id)  # type: ignore[arg-type]
        if found is None or found[1].status != "present":
            return None
        source_table, source = found
        system = self.source_tables[source_table.id][0]
        if kind == "retyped":
            translated = translate_type(self.platform, source.data_type, engine=system.engine)
            if translated.data_type == column.data_type:
                return None
            kept = [f for f in column.review_flags if f.get("code") not in TYPE_FLAGS]
            flags = [{"code": f.code, "message": f.message} for f in translated.flags]
            self.changes.append(
                StructuralChange(
                    "dw_column", column.id, "retype", column.data_type, translated.data_type
                )
            )
            return {
                "table": table,
                "column": column,
                "set": {"data_type": translated.data_type, "review_flags": [*kept, *flags]},
            }
        if kind in ("now_nullable", "now_not_null"):
            if source.is_nullable == column.is_nullable:
                return None
            self.changes.append(
                StructuralChange(
                    "dw_column", column.id, "nullability", column.is_nullable, source.is_nullable
                )
            )
            return {"table": table, "column": column, "set": {"is_nullable": source.is_nullable}}
        # renamed
        siblings = list(
            self.db.scalars(sa.select(DwColumnRecord).where(DwColumnRecord.table_id == table.id))
        )
        name = _renamed_name(self.platform, source, siblings, column)
        if name != column.name:
            self.changes.append(
                StructuralChange("dw_column", column.id, "rename", column.name, name)
            )
        return {
            "table": table,
            "column": column,
            "set": {"name": name} if name != column.name else {},
            "source_table": source_table,
            "source_name": source.name,
        }

    def _table_rename(self, record: StagingSourceChangeRecord) -> dict[str, Any] | None:
        """A renamed source table: its Staging Table takes the name the naming rules give
        the new source name; its columns stay, their load SQL reads the new name."""
        table = self.db.get(DwTableRecord, record.dw_table_id)
        found = self.source_tables.get(record.source_table_id)
        if table is None or table.status == DELETED or found is None:
            return None
        system, source_table = found
        old_source = _staged_name(table)
        if source_table.status != "present" or old_source in (None, source_table.name):
            return None
        if self.taken is None:
            self.taken = _staging_names(self.db, self.warehouse.id)
        taken = self.taken - {table.name.lower()}
        try:
            name = _renamed_table_name(self.platform, system.code, source_table, taken)
        except ValueError:  # a non-Latin name not given its placeholder yet: as listed
            name = record.after or table.name
        self.taken.add(name.lower())  # the next rename of this accept does not take it
        if name != table.name:
            self.changes.append(StructuralChange("dw_table", table.id, "rename", table.name, name))
        return {
            "table": table,
            "set": {"name": name} if name != table.name else {},
            "source_table": source_table,
            "old_source": old_source,
        }

    def staging_items(self) -> list[DownstreamItem]:
        """The Staging part of the impact (each row's own change)."""
        items: list[DownstreamItem] = []
        for record, step in self.steps:
            kind = record.kind
            label = record.object_label
            if kind == "new_table":
                table = step["table"]
                present = [c for c in table.columns if c.status == "present"]
                hashed = sum(1 for c in present if c.id in self.pii)
                reason = _columns_text(len(present))
                if hashed:
                    reason += f", {hashed} PII {'column' if hashed == 1 else 'columns'} hashed"
                items.append(_item("add", "dw_table", record.id, label, reason))
            elif kind == "new_column":
                reason = "PII: hashed" if step["source"].id in self.pii else ""
                items.append(_item("add", "dw_column", record.id, label, reason))
            elif kind == "removed_table":
                n = sum(1 for c in self._columns_of(step["table"].id) if c.source_column_id)
                reason = f"and its {_columns_text(n)}"
                items.append(_item("delete", "dw_table", step["table"].id, label, reason))
            elif kind == "removed_column":
                items.append(_item("delete", "dw_column", step["column"].id, label, ""))
            elif kind == "retyped":
                after = type_label(step["set"]["data_type"])
                items.append(_item("retype", "dw_column", step["column"].id, label, after))
            elif kind in ("now_nullable", "now_not_null"):
                action = "make_nullable" if kind == "now_nullable" else "make_not_null"
                items.append(_item(action, "dw_column", step["column"].id, label, ""))
            elif "old_source" in step:
                table = step["table"]
                new = step["set"].get("name", table.name)
                label = f"{table.name} → {new}"
                items.append(_item("rename", "dw_table", table.id, label, "load SQL fixed"))
            else:
                column = step["column"]
                new = step["set"].get("name", column.name)
                items.append(
                    _item(
                        "rename",
                        "dw_column",
                        column.id,
                        f"{step['table'].name}.{column.name} → {new}",
                        "load SQL fixed",
                    )
                )
        return items

    def _columns_of(self, table_id: uuid.UUID) -> list[DwColumnRecord]:
        return list(
            self.db.scalars(
                sa.select(DwColumnRecord)
                .where(DwColumnRecord.table_id == table_id)
                .order_by(DwColumnRecord.ordinal, DwColumnRecord.id)
            )
        )

    # -- applying ----------------------------------------------------------------------

    def apply(self, user: User, workspace_id: uuid.UUID, now: datetime, clock: Clock) -> None:
        """Apply the Staging part (after the ``Downstream`` port applied what it reaches)."""
        rules = editing_rules(clock)
        new_tables: list[tuple[StagingSystem, StagingTable]] = []
        for record, step in self.steps:
            kind = record.kind
            if kind == "new_table":
                new_tables.append((step["system"], step["table"]))
            elif kind == "removed_table":
                rules._soft_delete_table(self.db, user, workspace_id, step["table"], now)
            elif kind == "removed_column":
                column = step["column"]
                if self.db.get(DwColumnRecord, column.id) is not None:
                    rules._delete_column(self.db, user, workspace_id, step["table"], column, now)
            elif kind == "new_column":
                self._add_column(user, workspace_id, step, now)
            elif "old_source" in step:
                continue  # renamed first, by ``rename_tables``
            else:
                self._set_column(user, workspace_id, step, now)
                if kind == "renamed":
                    self._take_rename(user, workspace_id, step, now)
            self.db.flush()
        if new_tables:
            self._add_tables(user, workspace_id, new_tables, now)

    def rename_tables(self, user: User, workspace_id: uuid.UUID, now: datetime) -> None:
        """Rename the Staging Tables of renamed source tables, before the ``Downstream``
        port applies what reaches them: the mappings it rewrites resolve the new names."""
        for _record, step in self.steps:
            if "old_source" in step:
                self._set_table(user, workspace_id, step, now)
                self._take_table_rename(user, workspace_id, step, now)
        self.db.flush()

    def fix_load_sql(self, user: User, workspace_id: uuid.UUID, now: datetime) -> None:
        """A rejected rename: the table or column keeps its name, its load SQL reads the new
        one."""
        for record, step in self.steps:
            if "old_source" in step:
                self._take_table_rename(user, workspace_id, step, now)
            elif record.kind == "renamed":
                self._take_rename(user, workspace_id, step, now)

    def _take_table_rename(
        self, user: User, workspace_id: uuid.UUID, step: dict[str, Any], now: datetime
    ) -> None:
        """Every column's load SQL reads the source table's new name, which becomes the
        name the table is staged from (so the rename is not listed again)."""
        table: DwTableRecord = step["table"]
        source_table: StagingTable = step["source_table"]
        old, new = step["old_source"], source_table.name
        for mapping in self.db.scalars(
            sa.select(ColumnMappingRecord)
            .join(DwColumnRecord, DwColumnRecord.id == ColumnMappingRecord.dw_column_id)
            .where(DwColumnRecord.table_id == table.id, ColumnMappingRecord.branch_id.is_(None))
            .with_for_update(of=ColumnMappingRecord)
        ):
            if not mapping.sql_expression:
                continue  # nothing reads the source yet
            sql = _retabled_sql(self.platform, mapping, source_table.db_schema, old, new)
            self._write_sql(user, workspace_id, mapping, sql, now)
        table.generated = {**(table.generated or {}), **staged_from(new)}  # type: ignore[dict-item]

    def _set_table(
        self, user: User, workspace_id: uuid.UUID, step: dict[str, Any], now: datetime
    ) -> None:
        table, fields = step["table"], step["set"]
        if not fields:
            return
        old = {f: getattr(table, f) for f in fields}
        for field, value in fields.items():
            setattr(table, field, value)
        table.edited_fields = [f for f in table.edited_fields if f not in fields]
        table.version += 1
        table.updated_at = now
        self.db.flush()
        record_audit(
            self.db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="dw_table",
            entity_id=table.id,
            action=self.action,
            object_name=audit_names.table_name(self.db, table),
            old=old,
            new=dict(fields),
            at=now,
        )
        record_activity(
            self.db,
            workspace_id=workspace_id,
            actor_id=user.id,
            verb="dw_table.updated",
            object_type="dw_table",
            object_id=table.id,
            object_label=table.name,
            details={"layer": "staging", "source_change": True},
            at=now,
        )

    def _take_rename(
        self, user: User, workspace_id: uuid.UUID, step: dict[str, Any], now: datetime
    ) -> None:
        """The load SQL reads the source column's new name, which becomes the name the
        column is staged from (so the rename is not listed again)."""
        column: DwColumnRecord = step["column"]
        old = _staged_name(column)
        new = step["source_name"]
        if old is not None and old != new:
            self._set_sql(user, workspace_id, column, step["source_table"], old, new, now)
        column.generated = {**(column.generated or {}), **staged_from(new)}  # type: ignore[dict-item]

    def _set_column(
        self, user: User, workspace_id: uuid.UUID, step: dict[str, Any], now: datetime
    ) -> None:
        column, table, fields = step["column"], step["table"], step["set"]
        if not fields:
            return
        old = {f: getattr(column, f) for f in fields}
        for field, value in fields.items():
            setattr(column, field, value)
        # Taking the source's value ends the user's override of it.
        column.edited_fields = [f for f in column.edited_fields if f not in fields]
        column.version += 1
        column.updated_at = now
        self.db.flush()
        record_audit(
            self.db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="dw_column",
            entity_id=column.id,
            action=self.action,
            object_name=audit_names.column_name(self.db, column),
            old=old,
            new=dict(fields),
            at=now,
        )
        _activity(
            self.db, user, workspace_id, "dw_column.updated", column.id, column.name, table, now
        )

    def _set_sql(
        self,
        user: User,
        workspace_id: uuid.UUID,
        column: DwColumnRecord,
        source_table: StagingTable,
        old: str,
        new: str,
        now: datetime,
    ) -> None:
        mapping = self.db.scalars(
            sa.select(ColumnMappingRecord)
            .where(
                ColumnMappingRecord.dw_column_id == column.id,
                ColumnMappingRecord.branch_id.is_(None),
            )
            .with_for_update()
        ).first()
        if mapping is None:  # pragma: no cover - every staging column has its mapping
            return
        sql = _renamed_sql(self.platform, mapping, source_table, old, new)
        self._write_sql(user, workspace_id, mapping, sql, now)

    def _write_sql(
        self,
        user: User,
        workspace_id: uuid.UUID,
        mapping: ColumnMappingRecord,
        sql: str,
        now: datetime,
    ) -> None:
        if sql == mapping.sql_expression:
            return
        old = {"sql_expression": mapping.sql_expression}
        mapping.sql_expression = sql
        mapping.updated_by = user.id
        mapping.version += 1
        mapping.updated_at = now
        self.db.flush()
        record_audit(
            self.db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="column_mapping",
            entity_id=mapping.id,
            action=self.action,
            object_name=audit_names.column_name(self.db, mapping.dw_column_id),
            old=old,
            new={"sql_expression": sql},
            at=now,
        )

    def _add_column(
        self, user: User, workspace_id: uuid.UUID, step: dict[str, Any], now: datetime
    ) -> None:
        table, source_table, source = step["table"], step["source_table"], step["source"]
        system = self.source_tables[source_table.id][0]
        if self.db.scalar(
            sa.select(DwColumnRecord.id).where(
                DwColumnRecord.table_id == table.id,
                DwColumnRecord.source_column_id == source.id,
            )
        ):
            return  # staged in the meantime
        columns = self._columns_of(table.id)
        name = column_names(
            self.platform,
            columns=[NameInput(str(source.id), source.name, source.placeholder_no)],
            taken={c.name for c in columns},
            max_length=NAME_MAX_LENGTH,
        )[str(source.id)]
        translated = translate_type(self.platform, source.data_type, engine=system.engine)
        hashed = source.id in self.pii
        plain = _source_sql(source_table, source.name)
        # New source columns go before the audit columns, which stay last.
        audits = [c for c in columns if c.role == "audit"]
        ordinal = max((c.ordinal for c in columns if c.role != "audit"), default=0) + 1
        for shift, audit in enumerate(audits, start=1):
            audit.ordinal = ordinal + shift
        self.db.flush()
        mapping_id = self.db.scalar(
            sa.select(TableMappingRecord.id).where(TableMappingRecord.dw_table_id == table.id)
        )
        rows = _Rows()
        _column_rows(
            rows,
            table.id,
            mapping_id,  # type: ignore[arg-type]
            ordinal,
            {
                "name": name.name,
                # Accepted PII starts hashed, as when the Staging Layer is generated.
                "data_type": dict(HASHED_TYPE) if hashed else translated.data_type,
                "is_nullable": source.is_nullable,
                "role": "attribute",
                "is_system": False,
                "source_column_id": source.id,
                "review_flags": [
                    {"code": f.code, "message": f.message}
                    for f in [*name.flags, *(() if hashed else translated.flags)]
                ],
                "mapping_type": "hashed" if hashed else "direct",
                "sql_expression": hashed_sql(self.platform, plain) if hashed else plain,
                "source_name": source.name,
            },
            now,
            user.id,
        )
        write_rows(self.db, rows)
        table.version += 1
        table.updated_at = now
        column_id = rows.columns[0]["id"]
        record_audit(
            self.db,
            workspace_id=workspace_id,
            actor_id=user.id,
            entity_type="dw_column",
            entity_id=column_id,
            action=self.action,
            object_name=audit_names.column_name(self.db, column_id),
            old=None,
            new={"name": name.name, "data_type": rows.columns[0]["data_type"]},
            at=now,
        )
        _activity(
            self.db, user, workspace_id, "dw_column.created", column_id, name.name, table, now
        )

    def _add_tables(
        self,
        user: User,
        workspace_id: uuid.UUID,
        tables: list[tuple[StagingSystem, StagingTable]],
        now: datetime,
    ) -> None:
        rules = NamingRules(**self.warehouse.naming_rules)
        taken = {
            n.lower()
            for n in self.db.scalars(
                sa.select(DwTableRecord.name).where(
                    DwTableRecord.data_warehouse_id == self.warehouse.id,
                    DwTableRecord.layer == "staging",
                )
            )
        }
        staged = set(
            self.db.scalars(
                sa.select(DwTableRecord.source_table_id).where(
                    DwTableRecord.data_warehouse_id == self.warehouse.id,
                    DwTableRecord.layer == "staging",
                    DwTableRecord.source_table_id.in_([t.id for _, t in tables]),
                )
            )
        )
        by_system: dict[uuid.UUID, tuple[StagingSystem, list[StagingTable]]] = {}
        for system, table in tables:
            if table.id not in staged:  # staged in the meantime otherwise
                by_system.setdefault(system.id, (system, []))[1].append(table)
        systems = [
            StagingSystem(
                s.id,
                s.code,
                s.engine,
                [
                    StagingTable(
                        t.id,
                        t.db_schema_id,
                        t.db_schema,
                        t.name,
                        t.kind,
                        t.placeholder_no,
                        [c for c in t.columns if c.status == "present"],
                    )
                    for t in ts
                ],
            )
            for s, ts in by_system.values()
        ]
        if not systems:
            return
        rows, _ = build_staging(
            user.id,
            self.warehouse.id,
            self.platform,
            (rules.load_ts_column, rules.source_system_column),
            systems,
            taken,
            now,
            self.pii,
        )
        write_rows(self.db, rows)
        for table in rows.tables:
            record_audit(
                self.db,
                workspace_id=workspace_id,
                actor_id=user.id,
                entity_type="dw_table",
                entity_id=table["id"],
                action=self.action,
                object_name=audit_names.table_name(self.db, table["id"]),
                old=None,
                new={"name": table["name"], "layer": "staging"},
                at=now,
            )
            record_activity(
                self.db,
                workspace_id=workspace_id,
                actor_id=user.id,
                verb="dw_table.created",
                object_type="dw_table",
                object_id=table["id"],
                object_label=table["name"],
                details={"layer": "staging", "source_change": True},
                at=now,
            )


def _item(
    action: Any, object_type: str, object_id: uuid.UUID, label: str, reason: str
) -> DownstreamItem:
    return DownstreamItem("staging", action, object_type, object_id, label, reason)


def _activity(
    db: Session,
    user: User,
    workspace_id: uuid.UUID,
    verb: str,
    object_id: uuid.UUID,
    label: str,
    table: DwTableRecord,
    at: datetime,
) -> None:
    record_activity(
        db,
        workspace_id=workspace_id,
        actor_id=user.id,
        verb=verb,
        object_type="dw_column",
        object_id=object_id,
        object_label=label,
        details={"layer": "staging", "table_id": str(table.id), "source_change": True},
        at=at,
    )


def _column_rows(
    rows: _Rows,
    table_id: uuid.UUID,
    mapping_id: uuid.UUID,
    ordinal: int,
    spec: dict[str, Any],
    at: datetime,
    actor_id: uuid.UUID,
) -> None:
    column_id = uuid.uuid4()
    rows.columns.append(
        {
            "id": column_id,
            "table_id": table_id,
            "name": spec["name"],
            "ordinal": ordinal,
            "data_type": spec["data_type"],
            "is_nullable": spec["is_nullable"],
            "role": spec["role"],
            "description": "",
            "is_system": spec["is_system"],
            "source_column_id": spec["source_column_id"],
            "review_flags": spec["review_flags"],
            "generated": staged_from(spec["source_name"]),
            "created_at": at,
            "updated_at": at,
            "version": 1,
        }
    )
    column_mapping_id = uuid.uuid4()
    rows.column_mappings.append(
        {
            "id": column_mapping_id,
            "table_mapping_id": mapping_id,
            "dw_column_id": column_id,
            "mapping_type": spec["mapping_type"],
            "rule_text": "",
            "sql_expression": spec["sql_expression"],
            "validation": {"unparsed": False, "errors": []},
            "updated_by": actor_id,
            "updated_at": at,
            "version": 1,
        }
    )
    rows.edges.append(
        {
            "id": uuid.uuid4(),
            "kind": "value",
            "from_type": "src_column",
            "from_id": spec["source_column_id"],
            "to_type": "dw_column",
            "to_id": column_id,
            "mapping_id": column_mapping_id,
        }
    )


__all__ = [
    "SourceChange",
    "SourceChangesService",
    "plan_rows",
    "waiting_removals",
]
