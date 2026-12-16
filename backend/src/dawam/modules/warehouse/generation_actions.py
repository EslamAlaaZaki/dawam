"""Change-only DW generation (#702): a Layer run's answer is a list of actions, each naming
the object it changes by its current name (``core.dim_customer``, ``core.dim_customer.city``).
Whatever no action mentions stays as it is. An action names every existing object by its
current name, never by the new name a rename of the same answer gives it (such an action is
skipped and says so); a table or column the answer adds is named by its own name.

``plan_actions`` checks each action on its own (its format, its target, objects DAWAM manages),
then the answer as a whole (a removal and another action on one object, two renames, two values
for one field), then everything together through the planner and its dry run, so the planner's
design and name rules apply as before. An invalid action is skipped with its reason, and so is
every action that depends on it (an ``add_column`` into a skipped ``add_table``, a foreign key to
it); the rest become the plan. The answer is never refused as a whole. An action that changes
nothing (an update to the same values, an index the table has, a column removal a table removal
covers) is dropped without a word. A removal becomes a ``delete`` item of its own. An optional
part never costs its action: an index DAWAM can't resolve is left out on its own
(``ActionPlan.left_out``), and only a bad ``add_index`` is skipped.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.platform.errors import ApiError

from .applied import ProposedItem
from .ddl import has_indexes
from .generation import (
    COLUMN,
    GENERATION,
    INDEX_LEFT_OUT,
    PROVENANCE,
    TABLE,
    GeneratedColumn,
    GeneratedIndex,
    GeneratedTable,
    GenerationPlan,
    KpiHint,
    _load,
    _Model,
    _Planner,
    _type,
)
from .indexes import INDEX
from .model_service import MODEL_LAYERS
from .removals import cascade
from .tables import DELETED, DataWarehouseRecord, DwColumnRecord, DwTableRecord

ACTIONS = (
    "add_table",
    "update_table",
    "rename_table",
    "remove_table",
    "add_column",
    "update_column",
    "rename_column",
    "remove_column",
    "add_index",
    "remove_index",
)
COLUMN_ACTIONS = frozenset({"add_column", "update_column", "rename_column", "remove_column"})
INDEX_ACTIONS = frozenset({"add_index", "remove_index"})
REMOVALS = frozenset({"remove_table", "remove_column", "remove_index"})
DEPENDS = "Depends on a skipped action."
JOINT = (
    "DAWAM could not plan this action together with the rest of the answer: send it again on "
    "its own, or leave it out."
)
MALFORMED = "Malformed: DAWAM could not read this action; check each field's type and values."
MANAGED = (
    "DAWAM manages this object (the date dimension, keys, SCD and audit columns); leave it out."
)


@dataclass(frozen=True)
class DesignAction:
    """One action of the model's answer, its target by current name."""

    action: str
    target: str
    new_name: str | None = None
    """A rename's new name (the table's or the column's own name only)."""
    table: GeneratedTable | None = None
    """``add_table``: the new table, its columns and indexes."""
    column: GeneratedColumn | None = None
    """``add_column``: the new column."""
    fields: Mapping[str, Any] = field(default_factory=dict)
    """``update_table`` / ``update_column``: only the fields it changes."""
    columns: Sequence[str] = ()
    """``add_index`` / ``remove_index``: the index's columns, in order."""
    why: str = ""
    reason: str = ""
    """A removal's reason."""


@dataclass(frozen=True)
class ActionPlan:
    plan: GenerationPlan
    skipped: dict[int, str]
    """The skipped actions (their index in the answer) and why."""
    dropped: frozenset[int]
    """Actions that changed nothing, left out without a word."""
    left_out: list[tuple[int, DesignAction, str]] = field(default_factory=list)
    """Optional parts of kept actions DAWAM left out on their own: an index of a table the
    action ``i`` adds that it can't resolve, as the ``add_index`` that would add it, and why.
    (A bad ``add_index`` is skipped itself.)"""


def plan_actions(
    db: Session,
    warehouse: DataWarehouseRecord,
    actions: Sequence[DesignAction],
    *,
    layer: str,
    kpis: Sequence[KpiHint] = (),
) -> ActionPlan:
    """The plan of the valid actions, and the skipped ones with their reasons. Nothing is
    changed."""
    deleted = {
        (t_layer, name.lower())
        for t_layer, name in db.execute(
            sa.select(DwTableRecord.layer, DwTableRecord.name).where(
                DwTableRecord.data_warehouse_id == warehouse.id,
                DwTableRecord.layer.in_(MODEL_LAYERS),
                DwTableRecord.status == DELETED,
            )
        )
    }
    run = _Actions(db, warehouse, _load(db, warehouse), deleted, layer, actions)
    run.check()
    return run.plan(kpis)


class _Actions:
    def __init__(
        self,
        db: Session,
        warehouse: DataWarehouseRecord,
        model: _Model,
        deleted: set[tuple[str, str]],
        layer: str,
        actions: Sequence[DesignAction],
    ) -> None:
        self._db = db
        self._warehouse = warehouse
        self._model = model
        self._deleted = deleted
        self._layer = layer
        self._actions = actions
        self.skipped: dict[int, str] = {}
        self.dropped: set[int] = set()
        self._deps: dict[int, set[int]] = {i: set() for i in range(len(actions))}
        self._table: dict[int, DwTableRecord] = {}
        self._column: dict[int, DwColumnRecord] = {}
        self._index: dict[int, uuid.UUID] = {}
        self._into: dict[int, int] = {}
        """An action on a table the answer adds -> that ``add_table``."""
        self._adds: dict[str, int] = {}
        self._new_names: dict[str, str] = {}
        """The new name a rename of the answer gives (``layer.table[.column]``) -> the
        object's current name: the answer names objects by their current name only."""
        self._removing: dict[str, int] = {}
        """``layer.table`` of each ``remove_table`` of the answer -> that action."""
        self._reuses: dict[int, int] = {}
        """An ``add_table`` that takes the name of a table the answer removes -> the removal."""
        self._covered: dict[int, int] = {}
        """A removal another removal of the answer takes with it -> that removal."""
        self._live = {(t.layer, t.name.lower()): t for t in model.tables}

    def _skip(self, i: int, reason: str) -> None:
        self.skipped.setdefault(i, reason)

    def _active(self) -> list[int]:
        return [
            i for i in range(len(self._actions)) if i not in self.skipped and i not in self.dropped
        ]

    # -- each action, then the answer ---------------------------------------------------

    def check(self) -> None:
        twice: set[int] = set()
        for i, a in enumerate(self._actions):
            if a.action == "add_table":
                key = a.target.lower()
                if key in self._adds:
                    twice |= {i, self._adds[key]}
                self._adds.setdefault(key, i)
        for i in twice:
            self._skip(i, f"Two add_table actions name {self._actions[i].target}: send one.")
        for i, a in enumerate(self._actions):
            if a.action == "rename_table" and a.new_name and a.target.count(".") == 1:
                layer = a.target.split(".")[0]
                self._new_names[f"{layer}.{a.new_name}".lower()] = a.target
            elif a.action == "rename_column" and a.new_name and a.target.count(".") == 2:
                table = a.target.rpartition(".")[0]
                self._new_names[f"{table}.{a.new_name}".lower()] = a.target
            elif a.action == "remove_table":
                self._removing.setdefault(a.target.lower(), i)
        for i, a in enumerate(self._actions):
            reason = self._check(i, a)
            if reason:
                self._skip(i, reason)
        self._link()
        self._contradictions()
        self._spread()
        self._settle()

    def _check(self, i: int, a: DesignAction) -> str | None:
        parts = a.target.split(".")
        size = 3 if a.action in COLUMN_ACTIONS else 2
        if len(parts) != size or not all(p.strip() for p in parts):
            return (
                "Name the column as layer.table.column (core.dim_customer.city)."
                if size == 3
                else "Name the table as layer.table (core.dim_customer)."
            )
        layer = parts[0].lower()
        if layer not in MODEL_LAYERS:
            return "The target starts with its Layer: core or mart."
        if layer != self._layer:
            return f"This run changes the {self._layer.title()} Layer only."
        missing = _missing(a)
        if missing:
            return missing
        key = (layer, parts[1].lower())
        table = self._live.get(key)
        if a.action == "add_table":
            if table is not None and a.target.lower() in self._removing:
                self._reuses[i] = self._removing[a.target.lower()]
                return None  # settled once the removal is (``_settle``)
            if table is not None:
                return (
                    f"{a.target} already exists: change it with update_table, add_column or "
                    "rename_table."
                )
            if key in self._deleted:
                return f"{a.target} is in the Deleted list: choose another name."
            return None
        if table is None:
            adder = self._adds.get(f"{layer}.{parts[1]}".lower())
            if adder is not None and a.action in ("add_column", "add_index"):
                self._into[i] = adder
                self._deps[i].add(adder)
                return None
            if key in self._deleted:
                return f"{layer}.{parts[1]} is deleted."
            return self._new_name(f"{layer}.{parts[1]}") or (
                f"There is no table {layer}.{parts[1]}."
            )
        if table.kind == "generated":
            return MANAGED
        self._table[i] = table
        if a.action in COLUMN_ACTIONS:
            column = next(
                (c for c in self._model.columns[table.id] if c.name.lower() == parts[2].lower()),
                None,
            )
            managed = column is not None and (
                column.is_system or (column.role == "sk" and table.kind in ("dimension", "bridge"))
            )
            if managed:
                return MANAGED
            if a.action == "add_column":
                if column is not None:
                    return f"{a.target} already exists: change it with update_column."
                return None
            if column is None:
                return self._new_name(a.target) or f"{table.name} has no column {parts[2]}."
            self._column[i] = column
            if a.action == "rename_column" and a.new_name == column.name:
                self.dropped.add(i)
            return None
        if a.action == "rename_table" and a.new_name == table.name:
            self.dropped.add(i)
        if a.action in INDEX_ACTIONS:
            if not has_indexes(self._warehouse.target_platform):
                return "This platform has no indexes."
            names = {c.id: c.name.lower() for c in self._model.columns[table.id]}
            wanted = [c.lower() for c in a.columns]
            found = next(
                (
                    r.id
                    for r, ids in self._model.indexes.get(table.id, [])
                    if [names.get(c) for c in ids] == wanted
                ),
                None,
            )
            if a.action == "remove_index":
                if found is None:
                    return f"{table.name} has no index on ({', '.join(a.columns)})."
                self._index[i] = found
            elif found is not None:
                self.dropped.add(i)  # the table has it
        return None

    @staticmethod
    def _refs(a: DesignAction) -> list[str]:
        """The tables an action's foreign keys name."""
        if a.action == "add_table" and a.table is not None:
            return [c.references for c in a.table.columns if c.references]
        if a.action == "add_column" and a.column is not None and a.column.references:
            return [a.column.references]
        if a.action == "update_column" and a.fields.get("references"):
            return [str(a.fields["references"])]
        return []

    def _new_name(self, name: str) -> str | None:
        """Why naming an object by the new name a rename of the answer gives is skipped."""
        current = self._new_names.get(name.lower())
        if current is None:
            return None
        return (
            f"{name} is the new name this answer gives {current}: name objects by their "
            f"current name ({current}) until the rename is accepted."
        )

    def _named(self, ref: str) -> list[str]:
        return [ref.lower(), f"{self._layer}.{ref}".lower()]

    def _existing(self, ref: str) -> DwTableRecord | None:
        """The table a foreign key's ``references`` names (``layer.table`` or a name of the
        run's Layer)."""
        for name in self._named(ref):
            layer, _, table = name.partition(".")
            found = self._live.get((layer, table))
            if found is not None:
                return found
        return None

    def _link(self) -> None:
        """What each action needs from the others of the answer: a table it adds (a foreign
        key to it), a column it adds (an index on it). A foreign key or an index that names
        an object by the new name a rename of the answer gives is skipped."""
        acts = self._actions
        columns: dict[tuple[str, str], int] = {}
        for i, a in enumerate(acts):
            if a.action == "add_column":
                table, _, name = a.target.rpartition(".")
                columns[(table.lower(), name.lower())] = i
        for i, a in enumerate(acts):
            for ref in self._refs(a):
                if self._existing(ref) is None:
                    renamed = next(filter(None, map(self._new_name, self._named(ref))), None)
                    if renamed:
                        self._skip(i, renamed)
                for name in self._named(ref):
                    j = self._adds.get(name)
                    if j is not None and j != i:
                        self._deps[i].add(j)
            if a.action == "add_index":
                for column in a.columns:
                    j = columns.get((a.target.lower(), column.lower()))
                    if j is not None:
                        self._deps[i].add(j)
                    elif i in self._table and not any(
                        c.name.lower() == column.lower()
                        for c in self._model.columns[self._table[i].id]
                    ):
                        renamed = self._new_name(f"{a.target}.{column}")
                        if renamed:
                            self._skip(i, renamed)

    def _contradictions(self) -> None:
        acts = self._actions
        live = self._active()
        removed_tables = {self._table[i].id: i for i in live if acts[i].action == "remove_table"}
        removed_columns = {self._column[i].id: i for i in live if acts[i].action == "remove_column"}
        # The foreign keys other tables have to a table the answer removes: its removal
        # removes them too (with the indexes that use them).
        fk_of: dict[uuid.UUID, int] = {}
        for table_id, j in removed_tables.items():
            for owner in self._model.tables:
                for c in self._model.columns[owner.id]:
                    if c.references_table_id == table_id and owner.id != table_id:
                        fk_of[c.id] = j
        # Tables whose key a remove_column of the answer names (skipped as DAWAM's or not):
        # a foreign key to one of them points at a column the answer removes.
        key_removed: dict[uuid.UUID, int] = {}
        for i, a in enumerate(acts):
            if a.action != "remove_column":
                continue
            layer, _, rest = a.target.lower().partition(".")
            name, _, column = rest.partition(".")
            owner = self._live.get((layer, name))
            if owner is not None and any(
                c.role == "sk" and c.name.lower() == column for c in self._model.columns[owner.id]
            ):
                key_removed[owner.id] = i
        clash: dict[int, str] = {}
        for i in live:
            a = acts[i]
            table = self._table.get(i)
            for ref in self._refs(a):
                target = self._existing(ref)
                if target is not None and target.id in key_removed:
                    clash[i] = (
                        f"References {ref}, whose key {acts[key_removed[target.id]].target} "
                        "this answer removes."
                    )
            if a.action in ("remove_table", "add_table"):
                pass
            elif table is not None and table.id in removed_tables:
                j = removed_tables[table.id]
                if a.action in ("remove_column", "remove_index"):
                    self._covered[i] = j  # the table's removal takes it
                    continue
                why = f"Removes {table.layer}.{table.name} and changes it too: send one of them."
                clash[i] = clash[j] = why
            column = self._column.get(i)
            if column is not None and column.id in fk_of and i not in clash:
                j = fk_of[column.id]
                if a.action == "remove_column":
                    self._covered[i] = j
                else:
                    clash[i] = clash[j] = (
                        f"Changes {a.target}, a foreign key to {acts[j].target}, which this "
                        "answer removes with it: send one of them."
                    )
            elif (
                a.action != "remove_column" and column is not None and column.id in removed_columns
            ):
                why = f"Removes {a.target} and changes it too: send one of them."
                clash[i] = clash[removed_columns[column.id]] = why
            if a.action in INDEX_ACTIONS and table is not None and i not in clash:
                own = {c.name.lower(): c.id for c in self._model.columns[table.id]}
                ids = [own.get(c.lower()) for c in a.columns]
                gone = [
                    removed_columns[c] if c in removed_columns else fk_of[c]
                    for c in ids
                    if c is not None and (c in removed_columns or c in fk_of)
                ]
                if gone and a.action == "remove_index":
                    self._covered[i] = gone[0]  # the column's removal takes it
                elif gone:
                    clash[i] = (
                        f"Indexes a column this answer removes ({acts[gone[0]].target}): "
                        "send one of them."
                    )
            for ref in self._refs(a):
                target = self._existing(ref)
                if target is not None and target.id in removed_tables:
                    clash[i] = f"References {ref}, which this answer removes."
        by_object: dict[uuid.UUID, list[int]] = {}
        added: dict[str, list[int]] = {}
        for i in live:
            a = acts[i]
            if i in clash or i in self.dropped:
                continue
            if a.action == "add_column":
                added.setdefault(a.target.lower(), []).append(i)
            elif a.action == "add_index":
                key = f"{a.target}({','.join(a.columns)})".lower()
                if key in added:
                    self.dropped.add(i)  # the same index twice
                added.setdefault(key, []).append(i)
            elif a.action in ("update_table", "rename_table"):
                by_object.setdefault(self._table[i].id, []).append(i)
            elif a.action in ("update_column", "rename_column"):
                by_object.setdefault(self._column[i].id, []).append(i)
        for ids in added.values():
            if len(ids) > 1 and acts[ids[0]].action == "add_column":
                # The last copy is the one an index of the answer names; the others go
                # without a word. Copies that differ leave one skipped line, not one each.
                *extra, last = ids
                self.dropped |= set(extra)
                if any(acts[i] != acts[last] for i in extra):
                    clash[last] = (
                        f"Adds {acts[last].target} {len(ids)} times, differently: send one."
                    )
        for ids in by_object.values():
            renames = [i for i in ids if acts[i].action.startswith("rename_")]
            if len({str(acts[i].new_name).lower() for i in renames}) > 1:
                for i in renames:
                    clash[i] = f"Renames {acts[i].target} twice: send one new name."
            elif len(renames) > 1:
                self.dropped |= set(renames[1:])
            values: dict[str, Any] = {}
            twice: set[str] = set()
            for i in ids:
                for name, value in acts[i].fields.items():
                    if name in values and values[name] != value:
                        twice.add(name)
                    values.setdefault(name, value)
            if twice:
                for i in ids:
                    if acts[i].action.startswith("update_"):
                        clash[i] = (
                            f"Gives {acts[i].target} two values for {', '.join(sorted(twice))}: "
                            "send one."
                        )
        for i, why in clash.items():
            self._skip(i, why)

    def _settle(self) -> None:
        """Once the answer's removals are final: what a kept removal takes with it is
        dropped, and so is nothing else; what relied on a skipped one depends on it."""
        for i, j in self._covered.items():
            if i in self.skipped or i in self.dropped:
                continue
            if j in self.skipped:
                self._skip(i, DEPENDS)
            else:
                self.dropped.add(i)
        for i, j in self._reuses.items():
            if i in self.skipped:
                continue
            if j in self.skipped:
                self._skip(i, DEPENDS)
            else:
                self._skip(
                    i,
                    f"This answer removes {self._actions[i].target}, and a removed table keeps "
                    "its name in the Deleted list until it is purged: choose another name.",
                )
        self._spread()

    def _spread(self) -> None:
        """Everything that needs a skipped action is skipped too."""
        grew = True
        while grew:
            grew = False
            for i in self._active():
                if self._deps[i] & set(self.skipped):
                    self._skip(i, DEPENDS)
                    grew = True

    # -- all together: the planner and its dry run --------------------------------------

    def plan(self, kpis: Sequence[KpiHint]) -> ActionPlan:
        while True:
            model = _load(self._db, self._warehouse)
            active = self._active()
            specs, exact, tables = self._specs(model, active)
            planner = _Planner(self._db, model, layer=self._layer)
            try:
                plan = planner.plan(specs)
            except ApiError as exc:
                if exc.code != "invalid_generation":
                    raise
                problems = [str(p) for p in (exc.details or {}).get("problems", [])]
                if not self._blame(problems, exact, tables):
                    if not exact:  # nothing of the answer is planned: only its removals
                        return self._bare(active)
                    for i in exact:  # nothing names one action: the design as a whole
                        self._skip(i, " ".join(problems)[:500])
                self._spread()
                continue
            except Exception:
                # Something in an action DAWAM could not read: find it, skip it, go on.
                self._db.rollback()
                if not (self._isolate(model, active) or self._leave_out(model, active)):
                    planned = [i for i in active if self._actions[i].action not in REMOVALS]
                    if not planned:
                        return self._bare(active)
                    for i in planned:
                        self._skip(i, JOINT)
                self._spread()
                continue
            left_out, told = self._left_out(planner, exact, active)
            planner.cover(self._cover(model, specs, active), kpis)
            items = [*plan.items, *self._removals(active)]
            notes = [n for n in plan.notes if n.code != INDEX_LEFT_OUT or n.object not in told]
            return ActionPlan(
                GenerationPlan(plan.origin, items, notes, self._layer),
                dict(self.skipped),
                frozenset(self.dropped),
                left_out,
            )

    def _left_out(
        self, planner: _Planner, exact: Mapping[int, set[str]], active: Sequence[int]
    ) -> tuple[list[tuple[int, DesignAction, str]], set[str]]:
        """The indexes the planner left out on their own: a bad ``add_index`` is skipped (and
        nothing needs it); an index of a table the answer adds is that ``add_table``'s
        left-out part. With the notes they replace."""
        acts = self._actions
        out: list[tuple[int, DesignAction, str]] = []
        told: set[str] = set()
        for where, index, why in planner.indexes_left_out:
            named = f"{where} index ({', '.join(index.columns)})"
            hits = [
                i for i in active if acts[i].action == "add_index" and named.lower() in exact[i]
            ]
            owner = next(
                (i for i in active if acts[i].action == "add_table" and where.lower() in exact[i]),
                None,
            )
            for i in hits:
                self._skip(i, why)
            if not hits and owner is not None:
                add = DesignAction(
                    "add_index", acts[owner].target, columns=list(index.columns), why=index.why
                )
                out.append((owner, add, why))
            if hits or owner is not None:
                told.add(named)
        return out, told

    def _bare(self, active: Sequence[int]) -> ActionPlan:
        """The plan of the answer's removals alone, when nothing else of it can be planned."""
        origin = "regeneration" if any(t.generation_key for t in self._model.tables) else "ai"
        return ActionPlan(
            GenerationPlan(origin, self._removals(active), [], self._layer),
            dict(self.skipped),
            frozenset(self.dropped),
        )

    def _needs(self, i: int) -> set[int]:
        """The action and every action it needs, however deep."""
        needs = {i}
        grew = True
        while grew:
            more = {d for n in needs for d in self._deps[n]} - needs
            grew = bool(more)
            needs |= more
        return needs

    def _leave_out(self, model: _Model, active: Sequence[int]) -> bool:
        """When only the actions together fail: skip the one whose leaving out (with what
        needs it) lets the rest plan; whether one was found."""
        for i in active:
            if self._actions[i].action in REMOVALS:
                continue
            rest = [j for j in active if i not in self._needs(j)]
            specs, _, _ = self._specs(model, rest)
            try:
                _Planner(self._db, model, layer=self._layer).plan(specs)
            except ApiError:
                pass
            except Exception:
                self._db.rollback()
                continue
            self._skip(i, JOINT)
            return True
        return False

    def _isolate(self, model: _Model, active: Sequence[int]) -> bool:
        """Plan each action alone (with what it needs) and skip those the planner cannot
        read at all; whether one was found."""
        found = False
        for i in active:
            if self._actions[i].action in REMOVALS:
                continue
            specs, _, _ = self._specs(model, sorted(self._needs(i) & set(active)))
            try:
                _Planner(self._db, model, layer=self._layer).plan(specs)
            except ApiError:
                pass
            except Exception:
                self._db.rollback()
                self._skip(i, MALFORMED)
                found = True
        return found

    def _blame(
        self, problems: Sequence[str], exact: Mapping[int, set[str]], tables: Mapping[int, set[str]]
    ) -> bool:
        """Skip the action(s) each problem comes from (``_culprits``)."""
        reasons: dict[int, list[str]] = {}
        for problem in problems:
            where, _, message = problem.partition(": ")
            for i in self._culprits(where.lower(), message, exact, tables):
                reasons.setdefault(i, []).append(message or problem)
        for i, found in reasons.items():
            # One that needs another skipped here is skipped for that, by ``_spread``.
            if not self._deps[i] & set(reasons):
                self._skip(i, " ".join(dict.fromkeys(found))[:500])
        return bool(reasons)

    def _culprits(
        self,
        where: str,
        message: str,
        exact: Mapping[int, set[str]],
        tables: Mapping[int, set[str]],
    ) -> list[int]:
        """The actions a problem is about: the one on that very object; else, on its table,
        those of its kind (a column's, an index's, the table's own) whose names the problem
        gives; else those of its kind; only then every action on the table (never for an
        index's problem: an index is optional)."""
        hits = [i for i in exact if where in exact[i]]
        if hits:
            return hits
        table, index, _ = where.partition(" index (")
        parts = table.split(".")
        table = ".".join(parts[:2])
        around = [i for i in tables if table in tables[i]]
        acts = self._actions
        if index:  # an index never costs its table (the planner leaves a bad one out)
            return [i for i in around if acts[i].action in INDEX_ACTIONS]
        if len(parts) > 2:
            kind = [
                i
                for i in around
                if acts[i].action in COLUMN_ACTIONS or acts[i].action == "add_table"
            ]
        else:
            kind = [i for i in around if exact[i] == tables[i]]
        text = f"{where} {message}".lower()
        named = [i for i in kind if any(name in text for name in self._names(i))]
        if len(named) == 1 or (named and len(named) < len(kind)):
            return named
        if len(kind) == 1:
            return kind
        return kind or around

    def _names(self, i: int) -> set[str]:
        """The names an action gives: its column's, its new name, its index's columns, the
        table its foreign key references."""
        a = self._actions[i]
        out = {a.target.rsplit(".", 1)[-1].lower(), str(a.new_name or "").lower()}
        out |= {c.lower() for c in a.columns}
        for ref in self._refs(a):
            out.add(ref.rsplit(".", 1)[-1].lower())
        return out - {""}

    def _specs(
        self, model: _Model, active: Sequence[int]
    ) -> tuple[list[GeneratedTable], dict[int, set[str]], dict[int, set[str]]]:
        """The tables the planner reads: each table the answer touches, with only the columns
        it touches (the rest stays as it is), and each table it adds. With, per action, the
        names a problem about it may give: its object's, and its table's."""
        acts = self._actions
        touched: dict[uuid.UUID, dict[str, Any]] = {}
        new: dict[int, dict[str, list[Any]]] = {}

        def entry(table: DwTableRecord) -> dict[str, Any]:
            return touched.setdefault(
                table.id,
                {"name": table.name, "fields": {}, "columns": {}, "new": [], "indexes": []},
            )

        for i in active:
            a = acts[i]
            if a.action in REMOVALS:
                continue
            if a.action == "add_table":
                new.setdefault(i, {"columns": [], "indexes": []})
                continue
            if i in self._into:
                spot = new.setdefault(self._into[i], {"columns": [], "indexes": []})
            else:
                spot = entry(self._table[i])
            if a.action == "rename_table":
                spot["name"] = a.new_name
            elif a.action == "update_table":
                spot["fields"].update(a.fields)
            elif a.action == "rename_column":
                spot["columns"].setdefault(self._column[i].id, {})["name"] = a.new_name
            elif a.action == "update_column":
                spot["columns"].setdefault(self._column[i].id, {}).update(a.fields)
            elif a.action == "add_column" and a.column is not None:
                column = replace(a.column, name=a.target.rsplit(".", 1)[1])
                spot["columns" if i in self._into else "new"].append(column)
            elif a.action == "add_index":
                spot["indexes"].append(GeneratedIndex(list(a.columns), a.why))

        specs: list[GeneratedTable] = []
        names: dict[uuid.UUID, set[str]] = {}
        for table in model.tables:
            e = touched.get(table.id)
            if e is None:
                continue
            names[table.id] = {
                f"{table.layer}.{table.name}".lower(),
                f"{table.layer}.{e['name']}".lower(),
            }
            fields = e["fields"]
            columns = [
                self._column_spec(model, c, e["columns"][c.id])
                for c in model.columns[table.id]
                if c.id in e["columns"]
            ]
            specs.append(
                GeneratedTable(
                    layer=table.layer,
                    name=e["name"],
                    kind=table.kind,
                    handle=model.handle_of[table.id],
                    description=fields.get("description", table.description or "") or "",
                    grain=fields.get("grain", table.grain),
                    fact_type=fields.get("fact_type", table.fact_type),
                    is_aggregate=bool(fields.get("is_aggregate", table.is_aggregate)),
                    scd_type=fields.get("scd_type", table.scd_type),
                    columns=[*columns, *e["new"]],
                    indexes=e["indexes"],
                )
            )
        for i, extra in new.items():
            spec = acts[i].table
            assert spec is not None
            specs.append(
                replace(
                    spec,
                    columns=[*spec.columns, *extra["columns"]],
                    indexes=[*spec.indexes, *extra["indexes"]],
                )
            )

        exact: dict[int, set[str]] = {}
        tables: dict[int, set[str]] = {}
        for i in active:
            a = acts[i]
            if a.action in REMOVALS:
                continue
            if a.action == "add_table":
                tables[i] = exact[i] = {a.target.lower()}
                continue
            if i in self._into:
                own = {acts[self._into[i]].target.lower()}
            else:
                own = names[self._table[i].id]
            tables[i] = own
            if a.action in COLUMN_ACTIONS:
                column = self._column.get(i)
                given = {a.target.rsplit(".", 1)[1]}
                if column is not None:
                    given |= {
                        column.name,
                        touched[self._table[i].id]["columns"]
                        .get(column.id, {})
                        .get("name", column.name),
                    }
                exact[i] = {f"{t}.{c}".lower() for t in own for c in given}
            elif a.action == "add_index":
                exact[i] = {f"{t} index ({', '.join(a.columns)})".lower() for t in own}
            else:
                exact[i] = set(own)
        return specs, exact, tables

    @staticmethod
    def _column_spec(
        model: _Model, column: DwColumnRecord, changes: Mapping[str, Any]
    ) -> GeneratedColumn:
        """An existing column as it is, with the answer's changes."""
        current = {
            "name": column.name,
            "data_type": _type(column.data_type),
            "role": column.role,
            "is_nullable": column.is_nullable,
            "additivity": column.additivity,
            "scd_type_override": column.scd_type_override,
            "references": model.handle_of.get(column.references_table_id)
            if column.references_table_id
            else None,
            "role_name": column.role_name,
            "description": column.description or "",
            "semantic_type": column.semantic_type,
        }
        merged = {**current, **changes}
        merged["description"] = merged["description"] or ""
        return GeneratedColumn(handle=model.handle_of[column.id], **merged)

    def _cover(
        self, model: _Model, specs: Sequence[GeneratedTable], active: Sequence[int]
    ) -> list[GeneratedTable]:
        """The Layer's tables as the plan leaves them, for the KPI coverage notes."""
        removed = {self._table[i].id for i in active if self._actions[i].action == "remove_table"}
        by_handle = {s.handle: s for s in specs if s.handle}
        out = [s for s in specs if not s.handle]
        for table in model.tables:
            if table.layer != self._layer or table.id in removed:
                continue
            kept = [
                GeneratedColumn(name=c.name, data_type={}, role=c.role)
                for c in model.columns[table.id]
            ]
            spec = by_handle.get(model.handle_of[table.id])
            if spec is not None:
                out.append(replace(spec, columns=[*spec.columns, *kept]))
            else:
                out.append(GeneratedTable(table.layer, table.name, table.kind, columns=kept))
        return out

    def _also(self, object_type: str, object_id: uuid.UUID, table_id: uuid.UUID) -> list[str]:
        found = cascade(self._db, self._warehouse, object_type, object_id, table_id)
        return found.also_removes() if found is not None else []

    def _removals(self, active: Sequence[int]) -> list[ProposedItem]:
        out: list[ProposedItem] = []
        for i in active:
            a = self._actions[i]
            if a.action not in REMOVALS:
                continue
            table = self._table[i]
            where = f"{table.layer}.{table.name}"
            if a.action == "remove_table":
                out.append(
                    ProposedItem(
                        key=f"r:{table.id}",
                        object_type=TABLE,
                        operation="delete",
                        object_id=table.id,
                        label=where,
                        payload={
                            "reason": a.reason,
                            "also_removes": self._also(TABLE, table.id, table.id),
                            PROVENANCE: GENERATION,
                        },
                    )
                )
            elif a.action == "remove_column":
                column = self._column[i]
                out.append(
                    ProposedItem(
                        key=f"r:{column.id}",
                        object_type=COLUMN,
                        operation="delete",
                        object_id=column.id,
                        label=f"{where}.{column.name}",
                        payload={
                            "table_id": str(table.id),
                            "reason": a.reason,
                            "also_removes": self._also(COLUMN, column.id, table.id),
                            PROVENANCE: GENERATION,
                        },
                    )
                )
            else:
                index_id = self._index[i]
                out.append(
                    ProposedItem(
                        key=f"r:{index_id}",
                        object_type=INDEX,
                        operation="delete",
                        object_id=index_id,
                        label=f"{where} (index {', '.join(a.columns)})",
                        payload={
                            "table_id": str(table.id),
                            "columns": list(a.columns),
                            "reason": a.reason,
                            PROVENANCE: GENERATION,
                        },
                    )
                )
        return out


def _missing(a: DesignAction) -> str | None:
    """What the action leaves out that it must give."""
    if a.action in ("rename_table", "rename_column") and not a.new_name:
        return "A rename gives `new_name`."
    if a.action in ("remove_table", "remove_column") and not a.reason.strip():
        return "A removal gives its `reason`."
    if a.action == "add_table" and a.table is None:
        return "add_table gives `table`: its kind, columns and indexes."
    if a.action == "add_column" and a.column is None:
        return "add_column gives `column`: its data_type and role."
    if a.action in ("update_table", "update_column") and not a.fields:
        return "An update gives the fields it changes."
    if a.action in INDEX_ACTIONS and not a.columns:
        return "An index action gives its `columns`, in order."
    return None
