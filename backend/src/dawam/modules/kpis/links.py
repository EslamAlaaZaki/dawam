"""A KPI's formula SQL and links, checked against the DW Schema (spec §6.13).

Formula SQL is one ``SELECT`` query written against the Core and Mart tables of the Data
Warehouse; sqlglot parses it in the target platform's dialect and every table and column it
names must exist there. Before the Data Warehouse is set up there is no schema to check
against, so the text is only parsed. A link points at a Core or Mart column, at the highest
Layer that holds the measure. All functions run in the caller's session.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
import sqlglot
from sqlalchemy.orm import Session
from sqlglot import exp
from sqlglot.errors import SqlglotError

from dawam.modules.warehouse import (
    SQL_DIALECTS,
    DwSchema,
    SchemaColumn,
    SchemaTable,
    clear_kpi_edges,
    describe_columns,
    mart_columns_reading,
    read_schema,
    replace_kpi_edges,
)
from dawam.platform.errors import ApiError

from .score_feed import touch_kpi_links
from .tables import CATALOG_STATES, MAX_LINKS, KpiLinkRecord, KpiRecord

WRITING = (exp.DML, exp.DDL, exp.Into, exp.Lock, exp.Command, exp.Copy)
"""Nodes that write or lock, which a SELECT can still hide: a data-modifying CTE
(``WITH x AS (DELETE ... RETURNING *) SELECT ...``), ``SELECT ... INTO``, ``FOR UPDATE``."""

MAX_PROBLEMS = 5
"""How many problems a refusal names."""


def _refused(message: str) -> ApiError:
    return ApiError(422, "invalid_kpi", message, {"field": "formula_sql"})


def _table_of(schema: DwSchema, table: exp.Table) -> SchemaTable | None:
    """The Core or Mart table a reference names; an unqualified name means the highest Layer."""
    name = table.name.lower()
    found = [t for t in schema.tables if t.name.lower() == name]
    if table.db:
        found = [
            t for t in found if schema.layer_schemas.get(t.layer, "").lower() == table.db.lower()
        ]
    return max(found, key=lambda t: t.layer == "mart", default=None)


def validate_formula(schema: DwSchema | None, sql: str) -> None:
    """422 ``invalid_kpi`` (field ``formula_sql``) unless ``sql`` is one SELECT query that
    fits ``schema`` (``None``: only parsed, with the platform unknown)."""
    dialect = SQL_DIALECTS.get(schema.platform) if schema is not None else None
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except SqlglotError as exc:
        raise _refused(f"The formula is not valid SQL: {str(exc).splitlines()[0]}") from None
    statements = [s for s in statements if s is not None]  # a trailing ";" parses to None
    if len(statements) != 1 or not isinstance(statements[0], exp.Query):
        raise _refused("The formula must be one SELECT query.")
    if statements[0].find(*WRITING):
        raise _refused("The formula must only read: no INSERT, UPDATE, DELETE, DDL, INTO or locks.")
    if schema is None:
        return
    tree = statements[0]
    opaque = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    opaque |= {s.alias.lower() for s in tree.find_all(exp.Subquery) if s.alias}
    outputs = {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
    problems: list[str] = []
    sources: dict[str, SchemaTable] = {}
    for reference in tree.find_all(exp.Table):
        if not isinstance(reference.this, exp.Identifier):
            continue  # a table function
        if not reference.db and reference.name.lower() in opaque:
            continue  # a CTE
        table = _table_of(schema, reference)
        if table is None:
            problems.append(f"`{reference.name}` is not a Core or Mart table")
        else:
            sources[(reference.alias or reference.name).lower()] = table
    for column in tree.find_all(exp.Column):
        if isinstance(column.this, exp.Star):
            continue
        name = column.name.lower()
        if column.table:
            qualifier = column.table.lower()
            if qualifier in opaque:
                continue
            table = sources.get(qualifier)
            if table is None:
                problems.append(f"`{column.table}` is not a table or alias in the query")
            elif name not in {c.name.lower() for c in table.columns}:
                problems.append(f"`{table.name}` has no column `{column.name}`")
        elif (
            name not in outputs
            and not opaque
            and not any(name in {c.name.lower() for c in t.columns} for t in sources.values())
        ):
            problems.append(f"No table in the query has a column `{column.name}`")
    if problems:
        shown = list(dict.fromkeys(problems))[:MAX_PROBLEMS]
        raise _refused("The formula does not fit the DW Schema: " + "; ".join(shown) + ".")


def schema_version(schema: DwSchema | None) -> str:
    """A fingerprint of the Core and Mart tables and columns a suggestion was made against."""
    digest = hashlib.sha256()
    for table in schema.tables if schema is not None else ():
        digest.update(f"{table.id}|{table.layer}|{table.name}|{table.kind}\n".encode())
        for c in table.columns:
            digest.update(f"{c.id}|{c.name}|{c.role}|{c.additivity}\n".encode())
    return digest.hexdigest()


def check_links(
    db: Session, workspace_id: uuid.UUID, column_ids: Sequence[uuid.UUID]
) -> list[SchemaColumn]:
    """The columns to link, in Layer, table and position order. 404 ``not_set_up`` when
    there is no Data Warehouse; 422 ``invalid_kpi_link`` for more than ``MAX_LINKS``, a column
    that is not a Core or Mart column of the Data Warehouse, or a Core column a Mart column
    is already mapped from (link the Mart column)."""
    ids = list(dict.fromkeys(column_ids))
    if not ids:
        return []
    if len(ids) > MAX_LINKS:
        raise ApiError(422, "invalid_kpi_link", f"A KPI links to at most {MAX_LINKS} columns.")
    found = describe_columns(db, workspace_id, ids)
    if len(found) != len(ids):
        if read_schema(db, workspace_id) is None:
            raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
        raise ApiError(
            422,
            "invalid_kpi_link",
            "A KPI links to Core or Mart columns of the Data Warehouse.",
            {"missing": [str(i) for i in ids if i not in {c.id for c in found}]},
        )
    problem = higher_layer_problem(
        found, mart_columns_reading(db, [c.id for c in found if c.layer == "core"])
    )
    if problem is not None:
        raise ApiError(422, "invalid_kpi_link", problem)
    return found


def higher_layer_problem(found: Sequence[SchemaColumn], higher: dict[uuid.UUID, str]) -> str | None:
    """Why linking ``found`` breaks the highest-Layer rule, given the Mart column that reads
    each Core column (``mart_columns_reading``); ``None`` when it doesn't."""
    named = ", ".join(
        f"{c.table_name}.{c.name} (use {higher[c.id]})" for c in found if c.id in higher
    )
    return f"Link the highest Layer that holds the measure: {named}." if named else None


def link_ids(db: Session, kpi_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        db.scalars(sa.select(KpiLinkRecord.dw_column_id).where(KpiLinkRecord.kpi_id == kpi_id))
    )


def write_links(db: Session, kpi_id: uuid.UUID, column_ids: Sequence[uuid.UUID]) -> None:
    """Make the KPI's links, and the lineage edges they stand for, exactly these columns."""
    db.execute(sa.delete(KpiLinkRecord).where(KpiLinkRecord.kpi_id == kpi_id))
    db.add_all(KpiLinkRecord(kpi_id=kpi_id, dw_column_id=i) for i in column_ids)
    db.flush()
    replace_kpi_edges(db, kpi_id, column_ids)
    touch_kpi_links(db, kpi_id)


def drop_links(db: Session, kpi_id: uuid.UUID) -> None:
    clear_kpi_edges(db, kpi_id)


def restore_links(db: Session, kpi_id: uuid.UUID) -> None:
    """Write the lineage edges of the links stored for ``kpi_id`` again (a KPI back in the
    KPIs tab); ``drop_links`` cleared them, the links themselves stayed."""
    replace_kpi_edges(db, kpi_id, link_ids(db, kpi_id))


def described(db: Session, workspace_id: uuid.UUID, kpi_id: uuid.UUID) -> list[SchemaColumn]:
    return describe_columns(db, workspace_id, link_ids(db, kpi_id))


def described_many(
    db: Session, workspace_id: uuid.UUID, kpi_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[SchemaColumn]]:
    """``described`` for many KPIs in two queries: each given KPI's linked columns, in the
    same order (KPIs without links are left out)."""
    if not kpi_ids:
        return {}
    pairs = db.execute(
        sa.select(KpiLinkRecord.kpi_id, KpiLinkRecord.dw_column_id).where(
            KpiLinkRecord.kpi_id.in_(kpi_ids)
        )
    ).all()
    columns = describe_columns(db, workspace_id, {column_id for _, column_id in pairs})
    kpis_of: dict[uuid.UUID, list[uuid.UUID]] = {}
    for kpi_id, column_id in pairs:
        kpis_of.setdefault(column_id, []).append(kpi_id)
    result: dict[uuid.UUID, list[SchemaColumn]] = {}
    for column in columns:
        for kpi_id in kpis_of.get(column.id, ()):
            result.setdefault(kpi_id, []).append(column)
    return result


def kpi_names(
    db: Session, workspace_id: uuid.UUID, kpi_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The name of each given id that is a KPI of the Workspace in the KPIs tab (live or
    accepted; others are left out)."""
    if not kpi_ids:
        return {}
    rows = db.execute(
        sa.select(KpiRecord.id, KpiRecord.name).where(
            KpiRecord.id.in_(kpi_ids),
            KpiRecord.workspace_id == workspace_id,
            KpiRecord.review_state.in_(CATALOG_STATES),
        )
    )
    return {kpi_id: name for kpi_id, name in rows}
