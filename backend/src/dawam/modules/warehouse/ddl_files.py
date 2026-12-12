"""The DDL files (spec §6.9, ADR 0016): one rerunnable file per DW table, kept up to date with
the model.

Pure: states in, file text out; nothing here reads the database. ``table_state`` is what DAWAM
knows of a table now (names, types, nullability, keys, indexes, comments, unknown-row values,
date settings); ``build`` starts a file from it (a new table, or a reset) and ``advance``
appends what changed between the last-known state and the current one, following the change
rules; ``render`` writes the file's text and ``run_all`` joins the files in a safe order.

A file is a list of lines, each a JSON object naming its section and what it is about (a
column, a foreign key or an index, by id). A line is rendered with the table's current names,
types and values, so a rename rewrites every earlier line by itself; the rename lines keep the
old names. Every statement checks the database first, so every line does nothing on a database
that already matches the model, and running a file again changes nothing. Deleted tables and
columns are never dropped: a deployed database keeps them.

A foreign key gets a constraint only when it points to a table with a surrogate key; none
points to a bridge, whose group key repeats, so a link to one is a comment line.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict
from typing import Any

from .calendar import DATE_KEY, TIME_KEY, date_dimension_of, date_rows, time_rows
from .ddl import (
    ROW_BATCH,
    UNKNOWN_MEMBER_KEY,
    DdlTable,
    constraint_name,
    create_schema,
    has_indexes,
    ident,
    identity_clause,
    index_name,
    quote,
    row_value,
    string_literal,
    translate_type,
    unknown_value,
)
from .platforms import TargetPlatform, platform_profile
from .service import DateDimension

State = dict[str, Any]
Line = dict[str, Any]

SECTIONS = (
    "Renames",
    "Table",
    "Columns",
    "Types and nullability",
    "Unknown row",
    "Rows",
    "Not null",
    "Foreign keys",
    "Indexes",
    "Comments",
)

# op -> (section, place inside the section: renames run before drops, drops before adds)
_OPS: dict[str, tuple[str, int]] = {
    "rename_schema": ("Renames", 0),
    "rename_table": ("Renames", 1),
    "rename_column": ("Renames", 2),
    "add_column": ("Columns", 0),
    "set_type": ("Types and nullability", 0),
    "set_nullable": ("Types and nullability", 0),
    "unknown_insert": ("Unknown row", 0),
    "unknown_update": ("Unknown row", 1),
    "unknown_fill": ("Unknown row", 1),
    "insert_rows": ("Rows", 0),
    "update_rows": ("Rows", 1),
    "set_pk": ("Foreign keys", 0),
    "rename_fk": ("Foreign keys", 1),
    "drop_fk": ("Foreign keys", 2),
    "add_fk": ("Foreign keys", 3),
    "rename_index": ("Indexes", 0),
    "drop_index": ("Indexes", 1),
    "create_index": ("Indexes", 2),
    "comment": ("Comments", 0),
}

LAYER_ORDER = ("staging", "core", "mart")
_KIND_ORDER = {"staging": 0, "dimension": 0, "generated": 0, "bridge": 1, "fact": 2, "other": 3}
"""Inside a Layer: dimensions (the generated ones too), then bridges, then facts."""

_SETTING_COLUMNS = {
    "weekend_days": ("is_weekend",),
    "fiscal_year_start_month": ("fiscal_year", "fiscal_quarter", "fiscal_month"),
}
"""The date dimension's columns whose values follow a setting."""


# --- state ----------------------------------------------------------------------------


def _key_columns(table: DdlTable) -> list[Any]:
    # A bridge's group key repeats once per member, so its key is the group key plus the
    # foreign keys.
    roles = ("sk", "fk") if table.kind == "bridge" else ("sk",)
    return [c for c in table.columns if c.role in roles]


def table_state(
    platform: TargetPlatform,
    schemas: Mapping[str, str],
    table: DdlTable,
    tables: Mapping[Any, DdlTable],
    dates: DateDimension,
) -> State:
    """What DAWAM knows of ``table`` now, as JSON. ``tables`` holds every table of the Data
    Warehouse by id, for the targets of its foreign keys."""
    foreign_keys, links = [], []
    for column in table.columns:
        target = tables.get(column.references_table_id)
        if target is None:
            continue
        if target.kind == "bridge":
            links.append(
                {"column": str(column.id), "schema": schemas[target.layer], "table": target.name}
            )
            continue
        key = next((c for c in target.columns if c.role == "sk"), None)
        if key is not None:
            foreign_keys.append(
                {
                    "column": str(column.id),
                    "target": str(target.id),
                    "layer": target.layer,
                    "schema": schemas[target.layer],
                    "table": target.name,
                    "key": key.name,
                }
            )
    unknown = None
    has_key = any(c.role == "sk" for c in table.columns)
    if table.kind in ("dimension", "generated") and table.unknown_member is not None and has_key:
        unknown = {str(c.id): unknown_value(platform, table, c) for c in table.columns}
    names = {c.name for c in table.columns}
    rows: dict[str, Any] | None = None
    if table.kind == "generated" and DATE_KEY in names:
        settings = asdict(dates)
        rows = {"kind": "date", "settings": {**settings, "weekend_days": list(dates.weekend_days)}}
    elif table.kind == "generated" and TIME_KEY in names:
        rows = {"kind": "time"}
    return {
        "platform": platform,
        "layer": table.layer,
        "kind": table.kind,
        "schema": schemas[table.layer],
        "name": table.name,
        "description": table.description,
        "columns": [
            {
                "id": str(c.id),
                "name": c.name,
                "type": {k: c.data_type.get(k) for k in ("type", "length", "precision", "scale")},
                "nullable": c.is_nullable,
                "role": c.role,
                "description": c.description,
            }
            for c in table.columns
        ],
        "key": [str(c.id) for c in _key_columns(table)],
        "foreign_keys": foreign_keys,
        "links": links,
        "indexes": [
            {"id": str(i.id), "columns": [str(c) for c in i.column_ids]}
            for i in table.indexes
            if i.column_ids
        ]
        if has_indexes(platform)
        else [],
        "unknown": unknown,
        "rows": rows,
    }


def same_state(stored: State, current: State) -> bool:
    """Whether nothing changed since ``stored`` (which also remembers dropped names)."""
    return {k: v for k, v in stored.items() if k != "dropped"} == current


def path_of(state: State) -> str:
    return f"{state['layer']}/{state['name']}.sql"


# --- lines ----------------------------------------------------------------------------


def _line(op: str, **fields: Any) -> Line:
    return {"section": _OPS[op][0], "op": op, **fields}


def _drop(lines: list[Line], op: str, column: Any = None, *, key: str = "column") -> None:
    lines[:] = [x for x in lines if not (x["op"] == op and x.get(key) == column)]


def _replace(lines: list[Line], op: str, column: Any = None) -> None:
    """Remove the earlier ``op`` lines of ``column`` and append a new one."""
    _drop(lines, op, column)
    lines.append(_line(op, column=column))


def _rename(lines: list[Line], op: str, subject: Any, old: str, new: str, key: str = "column"):
    """A rename line, merged into the subject's earlier one: a to b to c is "a or b to c"."""
    earlier = next((x for x in lines if x["op"] == op and x.get(key) == subject), None)
    if earlier is None:
        if old != new:
            lines.append(_line(op, **{key: subject}, **{"from": [old]}))
        return
    names = [n for n in dict.fromkeys([*earlier["from"], old]) if n != new]
    if names:
        earlier["from"] = names
    else:
        lines.remove(earlier)


def _from(lines: Iterable[Line], op: str, subject: Any, key: str = "column") -> list[str]:
    return [n for x in lines if x["op"] == op and x.get(key) == subject for n in x["from"]]


def _fk_name(state: State, column_id: str) -> str:
    column = _columns(state)[column_id]
    return constraint_name(state["platform"], "fk", state["name"], column["name"])


def _index_name(state: State, index: Mapping[str, Any]) -> str:
    columns = _columns(state)
    names = [columns[c]["name"] for c in index["columns"]]
    return index_name(state["platform"], state["name"], names)


def _columns(state: State) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in state["columns"]}


def build(state: State) -> tuple[list[Line], State]:
    """A file from the current design: the ``CREATE``, keys, indexes, comments and rows, with
    no change lines (a new table, a reset, a file needed for the first time)."""
    lines: list[Line] = []
    if state["unknown"] is not None:
        lines.append(_line("unknown_insert"))
    if state["rows"] is not None:
        lines.append(_line("insert_rows"))
    lines += [_line("add_fk", column=fk["column"]) for fk in state["foreign_keys"]]
    lines += [_line("create_index", index=i["id"]) for i in state["indexes"]]
    if state["description"].strip():
        lines.append(_line("comment", column=None))
    lines += [_line("comment", column=c["id"]) for c in state["columns"] if c["description"]]
    return lines, {**state, "dropped": []}


def advance(lines: Sequence[Line], old: State, new: State) -> tuple[list[Line], State]:
    """``lines`` with what changed from ``old`` to ``new`` appended, and the earlier lines the
    change makes wrong removed or merged (the change rules)."""
    if old["platform"] != new["platform"]:
        return build(new)
    out = [dict(x) for x in lines]
    dropped = list(old.get("dropped", []))
    if old["schema"] != new["schema"]:
        _rename(out, "rename_schema", None, old["schema"], new["schema"])
    if old["name"] != new["name"]:
        _rename(out, "rename_table", None, old["name"], new["name"])
    before, now = _columns(old), _columns(new)
    for column_id, column in before.items():
        if column_id in now:
            continue
        # A deleted column: no drop line, and every earlier line for it goes.
        dropped += [column["name"], *_from(out, "rename_column", column_id)]
        out = [x for x in out if x.get("column") != column_id]
        for x in out:
            if x["op"] in ("unknown_update", "update_rows"):
                x["columns"] = [c for c in x["columns"] if c != column_id]
        out = [x for x in out if x.get("columns", True)]
    for column_id, column in now.items():
        was = before.get(column_id)
        if was is None:
            out.append(_line("add_column", column=column_id))
            if column["name"].lower() in {n.lower() for n in dropped}:
                # An older database may still hold a deleted column of this name.
                out.append(_line("set_type", column=column_id))
                if column["nullable"]:
                    out.append(_line("set_nullable", column=column_id))
            if column["description"]:
                out.append(_line("comment", column=column_id))
            continue
        _rename(out, "rename_column", column_id, was["name"], column["name"])
        if was["type"] != column["type"]:
            _replace(out, "set_type", column_id)
        if was["nullable"] != column["nullable"]:
            _replace(out, "set_nullable", column_id)
        if was["description"] != column["description"]:
            _replace(out, "comment", column_id)
    if old["description"] != new["description"]:
        _replace(out, "comment", None)
    if old["key"] != new["key"]:
        _drop(out, "set_pk")
        out.append(_line("set_pk"))
    _advance_foreign_keys(out, old, new)
    _advance_indexes(out, old, new)
    _advance_unknown(out, old, new)
    _advance_rows(out, old, new)
    return out, {**new, "dropped": list(dict.fromkeys(dropped))}


def _advance_foreign_keys(out: list[Line], old: State, new: State) -> None:
    before = {fk["column"]: fk for fk in old["foreign_keys"]}
    now = {fk["column"]: fk for fk in new["foreign_keys"]}
    columns = _columns(new)
    for column_id, fk in before.items():
        if column_id not in columns:
            continue  # the column is deleted: its lines went with it
        old_name = _fk_name(old, column_id)
        if column_id not in now or now[column_id]["target"] != fk["target"]:
            names = [old_name, *_from(out, "rename_fk", column_id)]
            if column_id in now:
                names.append(_fk_name(new, column_id))
            _drop(out, "rename_fk", column_id)
            _drop(out, "add_fk", column_id)
            out.append(_line("drop_fk", names=list(dict.fromkeys(names))))
            if column_id in now:
                out.append(_line("add_fk", column=column_id))
        else:
            _rename(out, "rename_fk", column_id, old_name, _fk_name(new, column_id))
    for column_id in now:
        if column_id not in before:
            out.append(_line("add_fk", column=column_id))


def _advance_indexes(out: list[Line], old: State, new: State) -> None:
    before = {i["id"]: i for i in old["indexes"]}
    now = {i["id"]: i for i in new["indexes"]}
    for index_id, index in before.items():
        old_name = _index_name(old, index)
        if index_id not in now or now[index_id]["columns"] != index["columns"]:
            names = [old_name, *_from(out, "rename_index", index_id, "index")]
            _drop(out, "rename_index", index_id, key="index")
            _drop(out, "create_index", index_id, key="index")
            out.append(_line("drop_index", names=list(dict.fromkeys(names))))
            if index_id in now:
                out.append(_line("create_index", index=index_id))
        else:
            new_name = _index_name(new, now[index_id])
            _rename(out, "rename_index", index_id, old_name, new_name, key="index")
    for index_id in now:
        if index_id not in before:
            out.append(_line("create_index", index=index_id))


def _advance_unknown(out: list[Line], old: State, new: State) -> None:
    if new["unknown"] is None:
        out[:] = [x for x in out if x["section"] != "Unknown row"]
        return
    if old["unknown"] is None:
        _drop(out, "unknown_insert")
        out.append(_line("unknown_insert"))
        return
    key = set(new["key"])
    changed = [
        c
        for c, value in new["unknown"].items()
        if c in old["unknown"] and old["unknown"][c] != value and c not in key
    ]
    added = [c for c in new["unknown"] if c not in old["unknown"] and new["unknown"][c] != "NULL"]
    out += [_line("unknown_fill", column=c) for c in added]
    if changed:
        earlier = [c for x in out if x["op"] == "unknown_update" for c in x["columns"]]
        out[:] = [x for x in out if x["op"] != "unknown_update"]
        out[:] = [x for x in out if not (x["op"] == "unknown_fill" and x["column"] in changed)]
        out.append(_line("unknown_update", columns=list(dict.fromkeys([*earlier, *changed]))))


def _advance_rows(out: list[Line], old: State, new: State) -> None:
    if new["rows"] is None:
        out[:] = [x for x in out if x["section"] != "Rows"]
        return
    if not any(x["op"] == "insert_rows" for x in out):
        out.append(_line("insert_rows"))
    if old["rows"] is None:
        return
    before, now = _columns(old), _columns(new)
    by_name = {c["name"]: c["id"] for c in new["columns"]}
    filled = {c for c in now if c not in before and c != new["key"][0]} if new["key"] else set()
    if new["rows"]["kind"] == "date" and old["rows"]["kind"] == "date":
        for setting, names in _SETTING_COLUMNS.items():
            if old["rows"]["settings"].get(setting) != new["rows"]["settings"].get(setting):
                filled |= {by_name[n] for n in names if n in by_name and by_name[n] in before}
    if not filled:
        return
    changed = [c["id"] for c in new["columns"] if c["id"] in filled]
    for x in out:
        if x["op"] == "update_rows":
            x["columns"] = [c for c in x["columns"] if c not in filled]
    out[:] = [x for x in out if x.get("columns", True)]
    out.append(_line("update_rows", columns=changed))


# --- dictionary lookups ----------------------------------------------------------------


def _stored(platform: str, name: str) -> str:
    """How the platform's catalog spells ``name``: unquoted names fold to lower case on
    PostgreSQL and to upper case on Oracle and Snowflake."""
    if ident(platform, name) != name:  # type: ignore[arg-type]
        return name
    if platform == "postgresql":
        return name.lower()
    if platform in ("oracle", "snowflake"):
        return name.upper()
    return name


class _Sql:
    """The statements of one table's file on one platform."""

    def __init__(self, state: State, lines: Sequence[Line] = ()) -> None:
        self.state = state
        self.lines = lines
        self.p: TargetPlatform = state["platform"]
        self.columns = _columns(state)

    # names and literals

    def id(self, name: str) -> str:
        return ident(self.p, name)

    def lit(self, name: str) -> str:
        """A catalog name as a string literal."""
        text = quote(self.p, _stored(self.p, name))
        return "N" + text if self.p == "sqlserver" else text

    def table(self, schema: str | None = None, name: str | None = None) -> str:
        return f"{self.id(schema or self.state['schema'])}.{self.id(name or self.state['name'])}"

    def obj(self, schema: str | None = None, name: str | None = None) -> str:
        """SQL Server: the table's name for ``OBJECT_ID``."""
        return string_literal(self.p, self.table(schema, name))

    def col(self, column_id: str) -> str:
        return self.id(self.columns[column_id]["name"])

    def type(self, column_id: str) -> str:
        return translate_type(self.p, self.columns[column_id]["type"])

    # catalog queries

    def has_schema(self, schema: str) -> str:
        if self.p == "sqlserver":
            return f"SELECT 1 FROM sys.schemas WHERE name = {self.lit(schema)}"
        if self.p == "oracle":
            return f"SELECT 1 FROM all_users WHERE username = {self.lit(schema)}"
        return f"SELECT 1 FROM information_schema.schemata WHERE schema_name = {self.lit(schema)}"

    def has_table(self, name: str, schema: str | None = None) -> str:
        schema = schema or self.state["schema"]
        if self.p == "sqlserver":
            return f"SELECT 1 FROM sys.tables WHERE object_id = OBJECT_ID({self.obj(schema, name)})"
        if self.p == "oracle":
            return (
                f"SELECT 1 FROM all_tables WHERE owner = {self.lit(schema)} "
                f"AND table_name = {self.lit(name)}"
            )
        if self.p == "bigquery":
            return (
                f"SELECT 1 FROM {self.id(schema)}.INFORMATION_SCHEMA.TABLES "
                f"WHERE table_name = {self.lit(name)}"
            )
        return (
            f"SELECT 1 FROM information_schema.tables WHERE table_schema = {self.lit(schema)} "
            f"AND table_name = {self.lit(name)}"
        )

    def column_query(self, name: str, extra: str = "") -> str:
        """The catalog row of one of the table's columns, with ``extra`` conditions."""
        s, t = self.state["schema"], self.state["name"]
        if self.p == "sqlserver":
            where = f"object_id = OBJECT_ID({self.obj()}) AND name = {self.lit(name)}"
            return f"SELECT 1 FROM sys.columns WHERE {where}{extra}"
        if self.p == "oracle":
            return (
                f"SELECT 1 FROM all_tab_columns WHERE owner = {self.lit(s)} "
                f"AND table_name = {self.lit(t)} AND column_name = {self.lit(name)}{extra}"
            )
        if self.p == "postgresql" and extra.startswith(" AND format_type"):
            return (
                "SELECT 1 FROM pg_attribute "
                f"WHERE attrelid = to_regclass({quote(self.p, self.table())}) "
                f"AND attname = {self.lit(name)} AND NOT attisdropped{extra}"
            )
        source = (
            f"{self.id(s)}.INFORMATION_SCHEMA.COLUMNS WHERE table_name = {self.lit(t)}"
            if self.p == "bigquery"
            else f"information_schema.columns WHERE table_schema = {self.lit(s)} "
            f"AND table_name = {self.lit(t)}"
        )
        return f"SELECT 1 FROM {source} AND column_name = {self.lit(name)}{extra}"

    def has_constraint(self, name: str) -> str:
        s, t = self.state["schema"], self.state["name"]
        if self.p == "postgresql":
            return (
                f"SELECT 1 FROM pg_constraint WHERE conname = {self.lit(name)} "
                f"AND conrelid = to_regclass({quote(self.p, self.table())})"
            )
        if self.p == "sqlserver":
            return (
                f"SELECT 1 FROM sys.objects WHERE name = {self.lit(name)} "
                f"AND parent_object_id = OBJECT_ID({self.obj()})"
            )
        if self.p == "oracle":
            return (
                f"SELECT 1 FROM all_constraints WHERE owner = {self.lit(s)} "
                f"AND table_name = {self.lit(t)} AND constraint_name = {self.lit(name)}"
            )
        source = (
            f"{self.id(s)}.INFORMATION_SCHEMA.TABLE_CONSTRAINTS WHERE "
            if self.p == "bigquery"
            else f"information_schema.table_constraints WHERE table_schema = {self.lit(s)} AND "
        )
        return (
            f"SELECT 1 FROM {source}table_name = {self.lit(t)} "
            f"AND constraint_name = {self.lit(name)}"
        )

    def has_index(self, name: str) -> str:
        s = self.state["schema"]
        if self.p == "postgresql":
            return (
                f"SELECT 1 FROM pg_indexes WHERE schemaname = {self.lit(s)} "
                f"AND indexname = {self.lit(name)}"
            )
        if self.p == "sqlserver":
            return (
                f"SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID({self.obj()}) "
                f"AND name = {self.lit(name)}"
            )
        return (
            f"SELECT 1 FROM all_indexes WHERE owner = {self.lit(s)} "
            f"AND index_name = {self.lit(name)}"
        )

    # the guard: run ``body`` only when every condition holds

    def guard(self, conditions: Sequence[str], body: Sequence[str]) -> str:
        cond = "\n     AND ".join(conditions)
        if self.p == "postgresql":
            inner = _indent(body, 4)
            return f"DO $$\nBEGIN\n  IF {cond} THEN\n{inner}\n  END IF;\nEND $$;"
        if self.p == "sqlserver":
            return f"IF {cond}\nBEGIN\n{_indent(body, 4)}\nEND;"
        if self.p == "oracle":
            run = [f"EXECUTE IMMEDIATE {quote(self.p, b.rstrip(';'))};" for b in body]
            return (
                "DECLARE\n  n NUMBER;\nBEGIN\n"
                f"  SELECT COUNT(*) INTO n FROM dual\n  WHERE {cond};\n"
                f"  IF n = 1 THEN\n{_indent(run, 4)}\n  END IF;\nEND;\n/"
            )
        if self.p == "snowflake":
            return (
                "EXECUTE IMMEDIATE $$\nDECLARE\n  n INTEGER;\nBEGIN\n"
                f"  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)\n  WHERE {cond};\n"
                f"  IF (n = 1) THEN\n{_indent(body, 4)}\n  END IF;\nEND;\n$$;"
            )
        return f"IF {cond} THEN\n{_indent(body, 2)}\nEND IF;"

    @staticmethod
    def exists(query: str) -> str:
        return f"EXISTS ({query})"

    @staticmethod
    def missing(query: str) -> str:
        return f"NOT EXISTS ({query})"


def _indent(lines: Iterable[str], by: int) -> str:
    pad = " " * by
    return "\n".join(pad + line if line else line for b in lines for line in b.split("\n"))


# --- types, as the catalog shows them ---------------------------------------------------

_PG_NAMES = {
    "SMALLINT": "smallint",
    "INTEGER": "integer",
    "BIGINT": "bigint",
    "REAL": "real",
    "DOUBLE PRECISION": "double precision",
    "BOOLEAN": "boolean",
    "TEXT": "text",
    "BYTEA": "bytea",
    "DATE": "date",
    "TIME": "time without time zone",
    "TIMESTAMP": "timestamp without time zone",
    "TIMESTAMPTZ": "timestamp with time zone",
    "UUID": "uuid",
    "JSONB": "jsonb",
    "NUMERIC": "numeric",
    "CHAR": "character(1)",
    "VARCHAR": "character varying",
}


def _sized_of(text: str) -> tuple[str, list[str]]:
    base, _, rest = text.partition("(")
    return base, [a.strip() for a in rest.rstrip(")").split(",")] if rest else []


def _type_check(sql: _Sql, column_id: str) -> str:
    """A condition that holds when the column's type in the database differs from the
    model's (and the column exists)."""
    name = sql.columns[column_id]["name"]
    text = sql.type(column_id)
    base, args = _sized_of(text)
    if sql.p == "postgresql":
        canonical = _PG_NAMES.get(text)
        if canonical is None:
            canonical = {
                "NUMERIC": "numeric",
                "CHAR": "character",
                "VARCHAR": "character varying",
            }[base] + f"({','.join(args)})"
        return sql.exists(
            sql.column_query(name, f" AND format_type(atttypid, atttypmod) <> '{canonical}'")
        )
    if sql.p == "sqlserver":
        match = f"TYPE_NAME(system_type_id) = '{base.lower()}'"
        if base in ("NVARCHAR", "NCHAR", "VARBINARY") and args:
            length = -1 if args[0] == "MAX" else int(args[0]) * (2 if base != "VARBINARY" else 1)
            match += f" AND max_length = {length}"
        elif base == "DECIMAL":
            match += f" AND precision = {args[0]} AND scale = {args[1]}"
        return sql.exists(sql.column_query(name, f" AND NOT ({match})"))
    if sql.p == "oracle":
        match = _oracle_match(text, base, args)
        return sql.exists(sql.column_query(name, f" AND NOT ({match})"))
    if sql.p == "snowflake":
        match = _snowflake_match(base, args)
        return sql.exists(sql.column_query(name, f" AND NOT ({match})"))
    return sql.exists(
        sql.column_query(name, f" AND REPLACE(data_type, ' ', '') <> '{text.replace(' ', '')}'")
    )


def _oracle_match(text: str, base: str, args: list[str]) -> str:
    if base == "NUMBER":
        if not args:
            return "data_type = 'NUMBER' AND data_precision IS NULL"
        scale = args[1] if len(args) > 1 else "0"
        return (
            f"data_type = 'NUMBER' AND data_precision = {args[0]} AND NVL(data_scale, 0) = {scale}"
        )
    if base in ("VARCHAR2", "CHAR"):
        return f"data_type = '{base}' AND char_length = {args[0]}"
    if base == "RAW":
        return f"data_type = 'RAW' AND data_length = {args[0]}"
    stored = {
        "TIMESTAMP": "TIMESTAMP(6)",
        "TIMESTAMP WITH TIME ZONE": "TIMESTAMP(6) WITH TIME ZONE",
    }
    return f"data_type = '{stored.get(text, text)}'"


def _snowflake_match(base: str, args: list[str]) -> str:
    if base in ("SMALLINT", "INTEGER", "BIGINT"):
        return "data_type = 'NUMBER' AND numeric_precision = 38 AND numeric_scale = 0"
    if base == "NUMBER":
        return (
            f"data_type = 'NUMBER' AND numeric_precision = {args[0]} AND numeric_scale = {args[1]}"
        )
    if base in ("VARCHAR", "CHAR"):
        length = args[0] if args else "16777216"
        return f"data_type = 'TEXT' AND character_maximum_length = {length}"
    if base == "BINARY":
        length = args[0] if args else "8388608"
        return f"data_type = 'BINARY' AND character_maximum_length = {length}"
    return f"data_type = '{'FLOAT' if base == 'DOUBLE' else base}'"


# --- statements -----------------------------------------------------------------------


def _create_table(sql: _Sql) -> str:
    state, p = sql.state, sql.p
    lines = []
    for column in state["columns"]:
        null = "" if column["nullable"] else " NOT NULL"
        identity = identity_clause(p, state["kind"]) if column["role"] == "sk" else ""
        lines.append(f"    {sql.id(column['name'])} {sql.type(column['id'])}{identity}{null}")
    if state["key"]:
        cols = ", ".join(sql.col(c) for c in state["key"])
        lines.append(f"    PRIMARY KEY ({cols}){' NOT ENFORCED' if p == 'bigquery' else ''}")
    body = ",\n".join(lines)
    create = f"CREATE TABLE {sql.table()} (\n{body}\n);"
    if p in ("postgresql", "snowflake", "bigquery"):
        return create.replace("CREATE TABLE", "CREATE TABLE IF NOT EXISTS", 1)
    if p == "sqlserver":
        return f"IF OBJECT_ID({sql.obj()}, N'U') IS NULL\n{create}"
    return sql.guard([sql.missing(sql.has_table(state["name"]))], [create])


def _rename_schema(sql: _Sql, line: Line) -> list[str]:
    new = sql.state["schema"]
    out = []
    for old in line["from"]:
        if sql.p in ("postgresql", "snowflake"):
            out.append(
                sql.guard(
                    [sql.exists(sql.has_schema(old)), sql.missing(sql.has_schema(new))],
                    [f"ALTER SCHEMA {sql.id(old)} RENAME TO {sql.id(new)};"],
                )
            )
        elif sql.p == "sqlserver":
            # SQL Server cannot rename a schema: the table moves to the new one.
            for name in [sql.state["name"], *_from(sql.lines, "rename_table", None)]:
                out.append(
                    sql.guard(
                        [
                            sql.exists(sql.has_table(name, old)),
                            sql.missing(sql.has_table(name, new)),
                        ],
                        [
                            create_schema(sql.p, new),
                            f"ALTER SCHEMA {sql.id(new)} TRANSFER {sql.table(old, name)};",
                        ],
                    )
                )
        else:
            out.append(_schema_by_hand(sql, old, new))
    return out


def _schema_by_hand(sql: _Sql, old: str, new: str) -> str:
    """Oracle and BigQuery cannot rename a schema: what the DBA does by hand."""
    name = sql.state["name"]
    term = platform_profile(sql.p).schema_term
    how = (
        f"export it and import it with Data Pump (REMAP_SCHEMA={old}:{new})"
        if sql.p == "oracle"
        else f"CREATE SCHEMA IF NOT EXISTS {sql.id(new)}; "
        f"CREATE TABLE {sql.table(new, name)} COPY {sql.table(old, name)}; "
        f"then DROP TABLE {sql.table(old, name)}"
    )
    return (
        f"-- {name} was in {term} {old}, now {new}: {platform_profile(sql.p).label} cannot "
        f"rename a {term}.\n-- By hand, before running this file, move the table: {how}.\n"
        f"-- Otherwise this file creates an empty {new}.{name}."
    )


def _rename_table(sql: _Sql, line: Line) -> list[str]:
    new, out = sql.state["name"], []
    for old in line["from"]:
        if sql.p == "sqlserver":
            statement = f"EXEC sp_rename {sql.obj(None, old)}, {string_literal(sql.p, new)};"
        elif sql.p == "snowflake":
            statement = f"ALTER TABLE {sql.table(None, old)} RENAME TO {sql.table()};"
        else:
            statement = f"ALTER TABLE {sql.table(None, old)} RENAME TO {sql.id(new)};"
        out.append(
            sql.guard(
                [sql.exists(sql.has_table(old)), sql.missing(sql.has_table(new))], [statement]
            )
        )
    return out


def _rename_column(sql: _Sql, line: Line) -> list[str]:
    new, out = sql.columns[line["column"]]["name"], []
    for old in line["from"]:
        if sql.p == "sqlserver":
            target = string_literal(sql.p, f"{sql.table()}.{sql.id(old)}")
            statement = f"EXEC sp_rename {target}, {string_literal(sql.p, new)}, N'COLUMN';"
        else:
            statement = f"ALTER TABLE {sql.table()} RENAME COLUMN {sql.id(old)} TO {sql.id(new)};"
        out.append(
            sql.guard(
                [sql.exists(sql.column_query(old)), sql.missing(sql.column_query(new))],
                [statement],
            )
        )
    return out


def _add_column(sql: _Sql, line: Line) -> list[str]:
    # Added nullable: a table with rows gets its values first (the unknown row, the date and
    # time rows), then the Not null step sets NOT NULL.
    column = sql.columns[line["column"]]
    spec = f"{sql.id(column['name'])} {sql.type(column['id'])}"
    if sql.p in ("postgresql", "snowflake", "bigquery"):
        return [f"ALTER TABLE {sql.table()} ADD COLUMN IF NOT EXISTS {spec};"]
    if sql.p == "sqlserver":
        literal = string_literal(sql.p, column["name"])
        return [
            f"IF COL_LENGTH({sql.obj()}, {literal}) IS NULL\n"
            f"    ALTER TABLE {sql.table()} ADD {spec};"
        ]
    return [
        sql.guard(
            [sql.missing(sql.column_query(column["name"]))],
            [f"ALTER TABLE {sql.table()} ADD ({spec});"],
        )
    ]


def _set_type(sql: _Sql, line: Line) -> list[str]:
    column = sql.columns[line["column"]]
    name, type_sql = sql.col(column["id"]), sql.type(column["id"])
    if sql.p == "postgresql":
        statement = (
            f"ALTER TABLE {sql.table()} ALTER COLUMN {name} TYPE {type_sql} "
            f"USING {name}::{type_sql};"
        )
    elif sql.p == "sqlserver":
        null = "NULL" if column["nullable"] else "NOT NULL"
        statement = f"ALTER TABLE {sql.table()} ALTER COLUMN {name} {type_sql} {null};"
    elif sql.p == "oracle":
        statement = f"ALTER TABLE {sql.table()} MODIFY ({name} {type_sql});"
    else:
        statement = f"ALTER TABLE {sql.table()} ALTER COLUMN {name} SET DATA TYPE {type_sql};"
    return [sql.guard([_type_check(sql, column["id"])], [statement])]


def _set_nullable(sql: _Sql, line: Line) -> list[str]:
    column = sql.columns[line["column"]]
    name, nullable = sql.col(column["id"]), column["nullable"]
    if sql.p == "bigquery" and not nullable:
        target = sql.table()
        return [
            f"-- BigQuery cannot make {column['name']} required on an existing table, so it "
            "stays nullable.\n-- By hand, once it has no empty values: recreate the table with "
            f"{column['name']} NOT NULL and copy the rows in\n"
            f"-- (CREATE TABLE ... AS SELECT * FROM {target}, then swap the names)."
        ]
    if sql.p == "sqlserver":
        check = f" AND is_nullable = {0 if nullable else 1}"
        null = "NULL" if nullable else "NOT NULL"
        statement = (
            f"ALTER TABLE {sql.table()} ALTER COLUMN {name} {sql.type(column['id'])} {null};"
        )
    elif sql.p == "oracle":
        check = f" AND nullable = '{'N' if nullable else 'Y'}'"
        statement = (
            f"ALTER TABLE {sql.table()} MODIFY ({name} {'NULL' if nullable else 'NOT NULL'});"
        )
    else:
        check = f" AND is_nullable = '{'NO' if nullable else 'YES'}'"
        action = "DROP NOT NULL" if nullable else "SET NOT NULL"
        statement = f"ALTER TABLE {sql.table()} ALTER COLUMN {name} {action};"
    return [sql.guard([sql.exists(sql.column_query(column["name"], check))], [statement])]


def _not_null(sql: _Sql, line: Line) -> list[str]:
    """The Not null step of an added column: set NOT NULL where it differs, once the rows
    have their values."""
    if sql.columns[line["column"]]["nullable"]:
        return []
    return _set_nullable(sql, line)


def _key_name(sql: _Sql) -> str:
    return sql.col(sql.state["key"][0])


def _from_one(sql: _Sql) -> str:
    return {"oracle": " FROM dual", "snowflake": " FROM (SELECT 1 AS one)"}.get(
        sql.p, " FROM (SELECT 1)" if sql.p == "bigquery" else ""
    )


def _unknown_insert(sql: _Sql, line: Line) -> list[str]:
    state = sql.state
    names = ", ".join(sql.id(c["name"]) for c in state["columns"])
    values = ", ".join(state["unknown"][c["id"]] for c in state["columns"])
    key = f"{_key_name(sql)} = {UNKNOWN_MEMBER_KEY}"
    missing = f"NOT EXISTS (SELECT 1 FROM {sql.table()} WHERE {key})"
    if sql.p == "sqlserver":
        insert = f"INSERT INTO {sql.table()} ({names})\nVALUES ({values});"
        if identity_clause(sql.p, state["kind"]):
            insert = (
                f"SET IDENTITY_INSERT {sql.table()} ON;\n{insert}\n"
                f"SET IDENTITY_INSERT {sql.table()} OFF;"
            )
        return [f"IF {missing}\nBEGIN\n{_indent([insert], 4)}\nEND;"]
    return [
        f"INSERT INTO {sql.table()} ({names})\nSELECT {values}{_from_one(sql)}\nWHERE {missing};"
    ]


def _differs(sql: _Sql, left: str, right: str) -> str:
    if sql.p == "oracle":
        return f"DECODE({left}, {right}, 0, 1) = 1"
    return f"{left} IS DISTINCT FROM {right}"


def _unknown_update(sql: _Sql, line: Line) -> list[str]:
    unknown = sql.state["unknown"]
    columns = [c for c in line["columns"] if c in sql.columns]
    sets = ", ".join(f"{sql.col(c)} = {unknown[c]}" for c in columns)
    differs = " OR ".join(_differs(sql, sql.col(c), unknown[c]) for c in columns)
    return [
        f"UPDATE {sql.table()} SET {sets}\n"
        f"WHERE {_key_name(sql)} = {UNKNOWN_MEMBER_KEY} AND ({differs});"
    ]


def _unknown_fill(sql: _Sql, line: Line) -> list[str]:
    c = line["column"]
    return [
        f"UPDATE {sql.table()} SET {sql.col(c)} = {sql.state['unknown'][c]}\n"
        f"WHERE {_key_name(sql)} = {UNKNOWN_MEMBER_KEY} AND {sql.col(c)} IS NULL;"
    ]


def _rows(state: State) -> list[dict[str, Any]]:
    if state["rows"]["kind"] == "date":
        return date_rows(date_dimension_of(state["rows"]["settings"]))
    return time_rows()


def _values(sql: _Sql, rows: Sequence[Mapping[str, Any]], names: Sequence[str]) -> list[str]:
    """The rows as a source the statement reads as ``v``, aliased to ``names``."""
    p = sql.p
    if p == "oracle":
        selects = [
            "SELECT "
            + ", ".join(f"{row_value(p, r[n])} AS {sql.id(n)}" for n in names)
            + " FROM dual"
            for r in rows
        ]
        return ["(", _indent([" UNION ALL\n".join(selects)], 4), ") v"]
    if p == "bigquery":
        structs = [
            "STRUCT(" + ", ".join(f"{row_value(p, r[n])} AS {sql.id(n)}" for n in names) + ")"
            for r in rows
        ]
        return ["UNNEST([", _indent([",\n".join(structs)], 4), "]) AS v"]
    tuples = ["(" + ", ".join(row_value(p, r[n]) for n in names) + ")" for r in rows]
    aliases = ", ".join(sql.id(n) for n in names)
    return ["(VALUES", _indent([",\n".join(tuples)], 4), f") AS v ({aliases})"]


def _batches(rows: Sequence[Any]) -> Iterable[Sequence[Any]]:
    for start in range(0, len(rows), ROW_BATCH):
        yield rows[start : start + ROW_BATCH]


def _row_names(state: State, rows: Sequence[Mapping[str, Any]]) -> list[str]:
    return [c["name"] for c in state["columns"] if c["name"] in rows[0]]


def _insert_rows(sql: _Sql, line: Line) -> list[str]:
    state = sql.state
    rows = _rows(state)
    names = _row_names(state, rows)
    key = sql.col(state["key"][0]) if state["key"] else sql.id(names[0])
    columns = ", ".join(sql.id(n) for n in names)
    what = "day" if state["rows"]["kind"] == "date" else "minute"
    out = [f"-- One row per {what}, inserted only where it is missing."]
    for batch in _batches(rows):
        source = "\n".join(_values(sql, batch, names))
        pick = "*" if sql.p in ("oracle", "bigquery") else "v.*"
        out.append(
            f"INSERT INTO {sql.table()} ({columns})\nSELECT {pick} FROM {source}\n"
            f"WHERE NOT EXISTS (SELECT 1 FROM {sql.table()} d WHERE d.{key} = v.{key});"
        )
    return out


def _update_rows(sql: _Sql, line: Line) -> list[str]:
    state = sql.state
    rows = _rows(state)
    changed = [sql.columns[c]["name"] for c in line["columns"] if c in sql.columns]
    changed = [n for n in changed if n in rows[0]]
    if not changed or not state["key"]:
        return []
    key_name = sql.columns[state["key"][0]]["name"]
    key, names = sql.id(key_name), [key_name, *changed]
    sets = ", ".join(f"{sql.id(n)} = v.{sql.id(n)}" for n in changed)
    differs = " OR ".join(_differs(sql, f"d.{sql.id(n)}", f"v.{sql.id(n)}") for n in changed)
    out = [f"-- Rows whose {', '.join(changed)} differ from the settings are updated."]
    for batch in _batches(rows):
        source = "\n".join(_values(sql, batch, names))
        if sql.p == "sqlserver":
            out.append(
                f"UPDATE d SET {sets}\nFROM {sql.table()} AS d\nJOIN {source}\n"
                f"ON d.{key} = v.{key}\nWHERE {differs};"
            )
        elif sql.p == "oracle":
            sets_d = ", ".join(f"d.{sql.id(n)} = v.{sql.id(n)}" for n in changed)
            out.append(
                f"MERGE INTO {sql.table()} d\nUSING {source}\nON (d.{key} = v.{key})\n"
                f"WHEN MATCHED THEN UPDATE SET {sets_d}\nWHERE {differs};"
            )
        else:
            out.append(
                f"UPDATE {sql.table()} AS d SET {sets}\nFROM {source}\n"
                f"WHERE d.{key} = v.{key} AND ({differs});"
            )
    return out


_DEPENDENTS = (
    "-- A key change first drops the foreign keys that point to the old key; their tables'\n"
    "-- files add them back (run-all.sql runs those files after this one)."
)


def _set_pk(sql: _Sql, line: Line) -> list[str]:
    """Replace the primary key where its columns differ from the model's. Other tables'
    foreign keys that point to the old key go with it (the database refuses to drop a key
    they depend on), and their own files add them back."""
    state, p = sql.state, sql.p
    wanted = ",".join(_stored(p, sql.columns[c]["name"]) for c in state["key"])
    cols = ", ".join(sql.col(c) for c in state["key"])
    add = f"ALTER TABLE {sql.table()} ADD PRIMARY KEY ({cols})" if cols else ""
    table_text = quote(p, sql.table())
    if p == "postgresql":
        add_line = f"\n    {add};" if add else ""
        return [
            _DEPENDENTS,
            "DO $$\nDECLARE\n  key_name TEXT;\n  key_columns TEXT;\nBEGIN\n"
            "  SELECT c.conname, string_agg(a.attname, ',' ORDER BY k.ord)\n"
            "  INTO key_name, key_columns\n  FROM pg_constraint c\n"
            "  CROSS JOIN LATERAL unnest(c.conkey) WITH ORDINALITY AS k (attnum, ord)\n"
            "  JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum\n"
            f"  WHERE c.conrelid = to_regclass({table_text}) AND c.contype = 'p'\n"
            "  GROUP BY c.conname;\n"
            f"  IF key_columns IS DISTINCT FROM {quote(p, wanted) if wanted else 'NULL'} THEN\n"
            "    IF key_name IS NOT NULL THEN\n"
            f"      EXECUTE format('ALTER TABLE {sql.table().replace(chr(39), chr(39) * 2)} "
            "DROP CONSTRAINT %I CASCADE', key_name);\n"
            f"    END IF;{add_line}\n  END IF;\nEND $$;",
        ]
    if p == "sqlserver":
        add_line = f"\n    {add};" if add else ""
        drop = (
            f"N'ALTER TABLE {sql.table().replace(chr(39), chr(39) * 2)} "
            "DROP CONSTRAINT ' + QUOTENAME(@key_name)"
        )
        dependents = (
            "SELECT @drop = STRING_AGG(CAST(N'ALTER TABLE ' "
            "+ QUOTENAME(OBJECT_SCHEMA_NAME(f.parent_object_id)) + N'.' "
            "+ QUOTENAME(OBJECT_NAME(f.parent_object_id)) "
            "+ N' DROP CONSTRAINT ' + QUOTENAME(f.name) AS NVARCHAR(MAX)), N'; ')\n"
            "FROM sys.foreign_keys f\n"
            "JOIN sys.key_constraints k ON k.parent_object_id = f.referenced_object_id "
            "AND k.unique_index_id = f.key_index_id\n"
            f"WHERE k.parent_object_id = OBJECT_ID({sql.obj()}) AND k.type = 'PK'"
        )
        return [
            _DEPENDENTS,
            "DECLARE @key_name SYSNAME, @key_columns NVARCHAR(MAX), @drop NVARCHAR(MAX);\n"
            "SELECT @key_name = k.name,\n"
            "       @key_columns = STRING_AGG(c.name, N',')\n"
            "           WITHIN GROUP (ORDER BY ic.key_ordinal)\n"
            "FROM sys.key_constraints k\n"
            "JOIN sys.index_columns ic ON ic.object_id = k.parent_object_id "
            "AND ic.index_id = k.unique_index_id\n"
            "JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id\n"
            f"WHERE k.parent_object_id = OBJECT_ID({sql.obj()}) AND k.type = 'PK'\n"
            "GROUP BY k.name;\n"
            f"IF ISNULL(@key_columns, N'') <> {string_literal(p, wanted)}\nBEGIN\n"
            "    IF @key_name IS NOT NULL\n    BEGIN\n"
            f"{_indent([dependents + ';'], 8)}\n"
            f"        SET @drop = CONCAT(@drop + N'; ', {drop});\n"
            f"        EXEC(@drop);\n    END;{add_line}\nEND;",
        ]
    if p == "oracle":
        differs = f"cols IS NULL OR cols <> {quote(p, wanted)}" if wanted else "cols IS NOT NULL"
        drop = f"ALTER TABLE {sql.table()} DROP PRIMARY KEY CASCADE"
        add_line = f"\n    EXECUTE IMMEDIATE {quote(p, add)};" if add else ""
        return [
            _DEPENDENTS,
            "DECLARE\n  cols VARCHAR2(4000);\nBEGIN\n"
            "  SELECT LISTAGG(cc.column_name, ',') WITHIN GROUP (ORDER BY cc.position) INTO cols\n"
            "  FROM all_constraints c\n"
            "  JOIN all_cons_columns cc ON cc.owner = c.owner "
            "AND cc.constraint_name = c.constraint_name\n"
            f"  WHERE c.owner = {sql.lit(state['schema'])} "
            f"AND c.table_name = {sql.lit(state['name'])} AND c.constraint_type = 'P';\n"
            f"  IF {differs} THEN\n"
            "    IF cols IS NOT NULL THEN\n"
            f"      EXECUTE IMMEDIATE {quote(p, drop)};\n"
            f"    END IF;{add_line}\n  END IF;\nEND;\n/",
        ]
    if p == "snowflake":
        add_line = f"\n    {add};" if add else ""
        return [
            _DEPENDENTS,
            "EXECUTE IMMEDIATE $$\nDECLARE\n  cols VARCHAR;\nBEGIN\n"
            f"  SHOW PRIMARY KEYS IN TABLE {sql.table()};\n"
            '  SELECT LISTAGG("column_name", \',\') WITHIN GROUP (ORDER BY "key_sequence")\n'
            "  INTO :cols FROM TABLE(RESULT_SCAN(LAST_QUERY_ID()));\n"
            f"  IF (cols IS DISTINCT FROM {quote(p, wanted) if wanted else 'NULL'}) THEN\n"
            "    IF (cols IS NOT NULL) THEN\n"
            f"      ALTER TABLE {sql.table()} DROP PRIMARY KEY CASCADE;\n"
            f"    END IF;{add_line}\n  END IF;\nEND;\n$$;",
        ]
    schema = sql.id(state["schema"])
    current = (
        "(SELECT STRING_AGG(k.column_name, ',' ORDER BY k.ordinal_position)\n"
        f"    FROM {schema}.INFORMATION_SCHEMA.KEY_COLUMN_USAGE k\n"
        f"    JOIN {schema}.INFORMATION_SCHEMA.TABLE_CONSTRAINTS t "
        "ON t.constraint_name = k.constraint_name\n"
        f"    WHERE t.table_name = {sql.lit(state['name'])} "
        "AND t.constraint_type = 'PRIMARY KEY')"
    )
    add_line = f"\n  {add} NOT ENFORCED;" if add else ""
    return [
        f"IF {current}\n   IS DISTINCT FROM {quote(p, wanted) if wanted else 'NULL'} THEN\n"
        f"  ALTER TABLE {sql.table()} DROP PRIMARY KEY IF EXISTS;{add_line}\nEND IF;"
    ]


def _fk(sql: _Sql, column_id: str) -> dict[str, Any] | None:
    return next((f for f in sql.state["foreign_keys"] if f["column"] == column_id), None)


def _add_fk(sql: _Sql, line: Line) -> list[str]:
    fk = _fk(sql, line["column"])
    if fk is None:
        return []
    name = _fk_name(sql.state, fk["column"])
    target = f"{sql.table(fk['schema'], fk['table'])} ({sql.id(fk['key'])})"
    add = (
        f"ALTER TABLE {sql.table()} ADD CONSTRAINT {sql.id(name)}\n"
        f"  FOREIGN KEY ({sql.col(fk['column'])}) REFERENCES {target}"
    )
    if sql.p == "bigquery":
        add = add.replace("ADD CONSTRAINT", "ADD CONSTRAINT IF NOT EXISTS", 1)
        return [f"{add} NOT ENFORCED;"]
    return [sql.guard([sql.missing(sql.has_constraint(name))], [f"{add};"])]


def _points_elsewhere(sql: _Sql, name: str, fk: Mapping[str, Any]) -> str:
    """A condition: the table has the foreign key ``name``, pointing to a table other than
    ``fk``'s target."""
    s, t = sql.state["schema"], sql.state["name"]
    ts, tt = fk["schema"], fk["table"]
    if sql.p == "postgresql":
        target = quote(sql.p, sql.table(ts, tt))
        return sql.exists(
            f"{sql.has_constraint(name)} AND confrelid IS DISTINCT FROM to_regclass({target})"
        )
    if sql.p == "sqlserver":
        return sql.exists(
            f"SELECT 1 FROM sys.foreign_keys WHERE name = {sql.lit(name)} "
            f"AND parent_object_id = OBJECT_ID({sql.obj()}) "
            f"AND referenced_object_id <> ISNULL(OBJECT_ID({sql.obj(ts, tt)}), 0)"
        )
    if sql.p == "oracle":
        return sql.exists(
            "SELECT 1 FROM all_constraints c JOIN all_constraints r "
            "ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name "
            f"WHERE c.owner = {sql.lit(s)} AND c.table_name = {sql.lit(t)} "
            f"AND c.constraint_name = {sql.lit(name)} "
            f"AND NOT (r.owner = {sql.lit(ts)} AND r.table_name = {sql.lit(tt)})"
        )
    if sql.p == "snowflake":
        return sql.exists(
            "SELECT 1 FROM information_schema.referential_constraints rc "
            "JOIN information_schema.table_constraints tc "
            "ON tc.constraint_schema = rc.unique_constraint_schema "
            "AND tc.constraint_name = rc.unique_constraint_name "
            f"WHERE rc.constraint_schema = {sql.lit(s)} AND rc.constraint_name = {sql.lit(name)} "
            f"AND NOT (tc.table_schema = {sql.lit(ts)} AND tc.table_name = {sql.lit(tt)})"
        )
    return sql.exists(
        f"SELECT 1 FROM {sql.id(s)}.INFORMATION_SCHEMA.CONSTRAINT_COLUMN_USAGE "
        f"WHERE constraint_name = {sql.lit(name)} AND table_name <> {sql.lit(tt)}"
    )


def _drop_fk(sql: _Sql, line: Line) -> list[str]:
    current = {_fk_name(sql.state, fk["column"]): fk for fk in sql.state["foreign_keys"]}
    out = []
    for name in line["names"]:
        drop = f"ALTER TABLE {sql.table()} DROP CONSTRAINT {sql.id(name)};"
        if name in current:
            # The key exists in the model under this name: drop it only where it points
            # elsewhere, so a database that matches keeps it.
            out.append(sql.guard([_points_elsewhere(sql, name, current[name])], [drop]))
        elif sql.p in ("postgresql", "sqlserver", "bigquery"):
            out.append(drop.replace("DROP CONSTRAINT", "DROP CONSTRAINT IF EXISTS", 1))
        else:
            out.append(sql.guard([sql.exists(sql.has_constraint(name))], [drop]))
    return out


def _rename_fk(sql: _Sql, line: Line) -> list[str]:
    if _fk(sql, line["column"]) is None:
        return []
    new, out = _fk_name(sql.state, line["column"]), []
    for old in line["from"]:
        if sql.p == "bigquery":
            # BigQuery cannot rename a constraint: the old one goes, the add makes the new.
            out.append(f"ALTER TABLE {sql.table()} DROP CONSTRAINT IF EXISTS {sql.id(old)};")
            continue
        if sql.p == "sqlserver":
            target = string_literal(sql.p, f"{sql.id(sql.state['schema'])}.{sql.id(old)}")
            statement = f"EXEC sp_rename {target}, {string_literal(sql.p, new)}, N'OBJECT';"
        else:
            statement = (
                f"ALTER TABLE {sql.table()} RENAME CONSTRAINT {sql.id(old)} TO {sql.id(new)};"
            )
        out.append(
            sql.guard(
                [sql.exists(sql.has_constraint(old)), sql.missing(sql.has_constraint(new))],
                [statement],
            )
        )
    return out


def _index(sql: _Sql, index_id: str) -> dict[str, Any] | None:
    return next((i for i in sql.state["indexes"] if i["id"] == index_id), None)


def _index_target(sql: _Sql, name: str) -> str:
    """How a statement names an index: schema-qualified where indexes live in a schema."""
    return f"{sql.id(sql.state['schema'])}.{sql.id(name)}" if sql.p != "sqlserver" else sql.id(name)


def _create_index(sql: _Sql, line: Line) -> list[str]:
    index = _index(sql, line["index"])
    if index is None:
        return []
    name = _index_name(sql.state, index)
    cols = ", ".join(sql.col(c) for c in index["columns"])
    if sql.p == "postgresql":
        return [f"CREATE INDEX IF NOT EXISTS {sql.id(name)} ON {sql.table()} ({cols});"]
    target = _index_target(sql, name)
    create = f"CREATE INDEX {target} ON {sql.table()} ({cols});"
    if sql.p == "sqlserver":
        return [f"IF NOT EXISTS ({sql.has_index(name)})\n    {create}"]
    return [sql.guard([sql.missing(sql.has_index(name))], [create])]


def _drop_index(sql: _Sql, line: Line) -> list[str]:
    current = {_index_name(sql.state, i) for i in sql.state["indexes"]}
    out = []
    for name in line["names"]:
        if name in current:
            continue  # the name says the columns, so an index of this name is the right one
        if sql.p == "postgresql":
            out.append(f"DROP INDEX IF EXISTS {_index_target(sql, name)};")
        elif sql.p == "sqlserver":
            out.append(f"DROP INDEX IF EXISTS {sql.id(name)} ON {sql.table()};")
        else:
            drop = f"DROP INDEX {_index_target(sql, name)};"
            out.append(sql.guard([sql.exists(sql.has_index(name))], [drop]))
    return out


def _rename_index(sql: _Sql, line: Line) -> list[str]:
    index = _index(sql, line["index"])
    if index is None:
        return []
    new, out = _index_name(sql.state, index), []
    for old in line["from"]:
        if sql.p == "sqlserver":
            target = string_literal(sql.p, f"{sql.table()}.{sql.id(old)}")
            statement = f"EXEC sp_rename {target}, {string_literal(sql.p, new)}, N'INDEX';"
        else:
            statement = f"ALTER INDEX {_index_target(sql, old)} RENAME TO {sql.id(new)};"
        out.append(
            sql.guard(
                [sql.exists(sql.has_index(old)), sql.missing(sql.has_index(new))], [statement]
            )
        )
    return out


def _comment(sql: _Sql, line: Line) -> list[str]:
    column_id = line.get("column")
    if column_id is not None and column_id not in sql.columns:
        return []
    column = None if column_id is None else sql.columns[column_id]["name"]
    text = sql.state["description"] if column is None else sql.columns[column_id]["description"]
    text = text.strip() and text
    p, target = sql.p, sql.table()
    if p == "sqlserver":
        return [_sqlserver_comment(sql, column, text)]
    if p == "bigquery":
        alter = "" if column is None else f" ALTER COLUMN {sql.id(column)}"
        value = quote(p, text) if text else "NULL"
        return [f"ALTER TABLE {target}{alter} SET OPTIONS (description = {value});"]
    empty = "NULL" if p == "postgresql" else "''"
    value = quote(p, text) if text else empty
    if column is None:
        return [f"COMMENT ON TABLE {target} IS {value};"]
    return [f"COMMENT ON COLUMN {target}.{sql.id(column)} IS {value};"]


def _sqlserver_comment(sql: _Sql, column: str | None, text: str) -> str:
    p = sql.p
    level = (
        f"@level0type = N'SCHEMA', @level0name = {string_literal(p, sql.state['schema'])}, "
        f"@level1type = N'TABLE', @level1name = {string_literal(p, sql.state['name'])}"
    )
    minor = "0"
    if column is not None:
        level += f", @level2type = N'COLUMN', @level2name = {string_literal(p, column)}"
        minor = f"COLUMNPROPERTY(OBJECT_ID({sql.obj()}), {string_literal(p, column)}, 'ColumnId')"
    exists = (
        "EXISTS (SELECT 1 FROM sys.extended_properties "
        f"WHERE major_id = OBJECT_ID({sql.obj()}) AND minor_id = {minor} "
        "AND name = N'MS_Description')"
    )
    if not text:
        return f"IF {exists}\n    EXEC sp_dropextendedproperty @name = N'MS_Description', {level};"
    value = f"@name = N'MS_Description', @value = {string_literal(p, text)}, {level}"
    return (
        f"IF {exists}\n    EXEC sp_updateextendedproperty {value};\n"
        f"ELSE\n    EXEC sp_addextendedproperty {value};"
    )


_RENDER: dict[str, Callable[[_Sql, Line], list[str]]] = {
    "rename_schema": _rename_schema,
    "rename_table": _rename_table,
    "rename_column": _rename_column,
    "add_column": _add_column,
    "set_type": _set_type,
    "set_nullable": _set_nullable,
    "unknown_insert": _unknown_insert,
    "unknown_update": _unknown_update,
    "unknown_fill": _unknown_fill,
    "insert_rows": _insert_rows,
    "update_rows": _update_rows,
    "set_pk": _set_pk,
    "rename_fk": _rename_fk,
    "drop_fk": _drop_fk,
    "add_fk": _add_fk,
    "rename_index": _rename_index,
    "drop_index": _drop_index,
    "create_index": _create_index,
    "comment": _comment,
}


# --- the file -------------------------------------------------------------------------


def _label(state: State) -> str:
    return platform_profile(state["platform"]).label


def render(lines: Sequence[Line], state: State) -> str:
    """The file's text: a header, then each section that has statements, in order."""
    sql = _Sql(state, lines)
    by_section: dict[str, list[str]] = {s: [] for s in SECTIONS}
    by_section["Table"] = [create_schema(sql.p, state["schema"]), _create_table(sql)]
    ordered = sorted(enumerate(lines), key=lambda x: (_OPS[x[1]["op"]][1], x[0]))
    for _, line in ordered:
        by_section[line["section"]] += _RENDER[line["op"]](sql, line)
        if line["op"] == "add_column":
            by_section["Not null"] += _not_null(sql, line)
    for link in state["links"]:
        name = sql.columns[link["column"]]["name"]
        by_section["Foreign keys"].append(
            f"-- {name} links to {link['schema']}.{link['table']}; "
            "group keys repeat in a bridge, so there is no constraint."
        )
    if sql.p == "sqlserver":
        by_section = {
            s: [x if x.startswith("--") else f"{x}\nGO" for x in statements]
            for s, statements in by_section.items()
        }
    header = (
        f"-- {state['schema']}.{state['name']} · DAWAM DDL for {_label(state)}\n"
        "-- Rerunnable: every statement checks the database first.\n"
        f"-- {_needs(state)}"
    )
    body = [
        f"-- {section}\n" + "\n\n".join(statements)
        for section, statements in by_section.items()
        if statements
    ]
    return "\n\n".join([header, *body]) + "\n"


def _needs(state: State) -> str:
    """The header line naming the files to run before this one: the tables its foreign keys
    point to."""
    own = path_of(state)
    needs = sorted(
        {
            f"{fk['layer']}/{fk['table']}.sql"
            for fk in state["foreign_keys"]
            if f"{fk['layer']}/{fk['table']}.sql" != own
        }
    )
    if not needs:
        return "Needs no other file first; run-all.sql runs every file in a safe order."
    return f"Run first: {', '.join(needs)} (or run run-all.sql, which runs every file in order)."


def run_order(states: Sequence[State], ids: Sequence[str]) -> list[int]:
    """The positions of ``states`` in a safe run order: Staging, then Core and Mart, each
    dimensions, bridges, facts; inside a group a table follows every table its foreign keys
    point to, then by name."""
    groups: dict[tuple[int, int], list[int]] = {}
    for i, state in enumerate(states):
        key = (LAYER_ORDER.index(state["layer"]), _KIND_ORDER.get(state["kind"], 3))
        groups.setdefault(key, []).append(i)
    position = {table_id: i for i, table_id in enumerate(ids)}
    out: list[int] = []
    for key in sorted(groups):
        members = set(groups[key])
        needs = {
            i: {
                position[fk["target"]]
                for fk in states[i]["foreign_keys"]
                if fk["target"] in position
                and position[fk["target"]] in members
                and position[fk["target"]] != i
            }
            for i in members
        }
        done: set[int] = set()
        while len(done) < len(members):
            ready = [i for i in members - done if needs[i] <= done]
            if not ready:  # a cycle: the rest by name
                ready = list(members - done)
            first = min(ready, key=lambda i: (states[i]["name"].lower(), ids[i]))
            done.add(first)
            out.append(first)
    return out


def run_all(platform: str, files: Sequence[tuple[str, str]]) -> str:
    """``run-all.sql``: every table file's full text, joined in run order (``files`` is
    ``(path, text)`` in that order)."""
    label = platform_profile(platform).label  # type: ignore[arg-type]
    header = (
        f"-- run-all · DAWAM DDL for {label}\n"
        "-- Every table file below, joined in a safe order: Staging, Core dimensions,\n"
        "-- bridges and facts, then Mart. Rerunnable: every statement checks the database first."
    )
    parts = [f"-- ===== {path} =====\n\n{text}" for path, text in files]
    return "\n\n".join([header, *parts]) if parts else header + "\n"
