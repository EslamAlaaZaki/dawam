"""The DDL files (spec §6.9, ADR 0016): the pure builder on a timeline of model changes, per
platform with golden files, the change rules one by one, the run order, and PostgreSQL, SQL
Server and Oracle running every version of the files on databases at different starting
points (Snowflake and BigQuery are checked as text only)."""

from __future__ import annotations

import dataclasses
import os
import re
import uuid
from collections.abc import Sequence
from pathlib import Path

import psycopg
import pymssql
import pytest
import sqlalchemy as sa

from dawam.modules.warehouse import TARGET_PLATFORMS, DateDimension
from dawam.modules.warehouse.ddl import DdlColumn, DdlIndex, DdlTable
from dawam.modules.warehouse.ddl_files import (
    advance,
    build,
    render,
    run_all,
    run_order,
    table_state,
)
from tests.sample_source.oracle import oracle_connect
from tests.sample_source.sqlserver import ADMIN as SQLSERVER_ADMIN

GOLDEN = Path(__file__).parent / "golden"
SCHEMAS = {"staging": "stg", "core": "core", "mart": "mart"}
DATES = DateDimension(start_year=2024, end_year=2024)


def col(n: int, name: str, kind: str, nullable=False, role="attribute", ref=None, desc="", **t):
    return DdlColumn(name, {"type": kind, **t}, nullable, role, ref, desc, uuid.UUID(int=n))


DIM_ID, FACT_ID, DATE_ID, BRIDGE_ID, TIME_ID = (uuid.UUID(int=n) for n in (100, 200, 300, 400, 500))
Version = tuple[list[DdlTable], dict, DateDimension]


def customer(**changes) -> DdlTable:
    table = DdlTable(
        DIM_ID,
        "core",
        "dim_customer",
        "dimension",
        [
            col(1, "customer_key", "bigint", role="sk"),
            col(2, "name", "string", length=20, desc="The customer's name"),
        ],
        {"surrogate_key": -1, "defaults": {}},
        description="Customers",
    )
    return dataclasses.replace(table, **changes)


def sales(*extra: DdlColumn, name="fact_sales", fk=True, indexes=None, **changes) -> DdlTable:
    key = col(
        10, "customer_key", "bigint", role="fk" if fk else "attribute", ref=DIM_ID if fk else None
    )
    table = DdlTable(
        FACT_ID,
        "core",
        name,
        "fact",
        [key, col(11, "qty", "integer", role="measure"), *extra],
        indexes=[DdlIndex(uuid.UUID(int=50), [key.id])] if indexes is None else indexes,
    )
    return dataclasses.replace(table, **changes)


def calendar(*extra: DdlColumn) -> DdlTable:
    return DdlTable(
        DATE_ID,
        "core",
        "dim_date",
        "generated",
        [
            col(30, "date_key", "integer", role="sk"),
            col(31, "full_date", "date"),
            col(32, "is_weekend", "boolean"),
            *extra,
        ],
        {"surrogate_key": -1, "defaults": {}},
    )


def clock(*extra: DdlColumn) -> DdlTable:
    return DdlTable(
        TIME_ID,
        "core",
        "dim_time",
        "generated",
        [col(60, "time_key", "integer", role="sk"), col(61, "hour_24", "integer"), *extra],
        {"surrogate_key": -1, "defaults": {}},
    )


class Warehouse:
    """The files of a Data Warehouse moving through model versions, as the sync keeps them."""

    def __init__(self, platform: str = "postgresql") -> None:
        self.platform = platform
        self.files: dict[uuid.UUID, tuple[list, dict]] = {}

    def save(
        self, tables: Sequence[DdlTable], schemas=SCHEMAS, dates=DATES, *, reset=False
    ) -> Warehouse:
        by_id = {t.id: t for t in tables}
        files = {}
        for t in tables:
            state = table_state(self.platform, schemas, t, by_id, dates)  # type: ignore[arg-type]
            old = self.files.get(t.id)
            files[t.id] = build(state) if old is None or reset else advance(*old, state)
        self.files = files
        return self

    def text(self, table_id: uuid.UUID) -> str:
        return render(*self.files[table_id])

    def run_all(self) -> str:
        items = list(self.files.values())
        order = run_order([s for _, s in items], [str(i) for i in self.files])
        texts = [
            (f"{items[i][1]['layer']}/{items[i][1]['name']}.sql", render(*items[i])) for i in order
        ]
        return run_all(self.platform, texts)


def section(text: str, title: str) -> str:
    """One section of a file, without its heading ("" when the file has none)."""
    parts = text.split(f"\n-- {title}\n", 1)
    if len(parts) == 1:
        return ""
    body = parts[1]
    ends = [
        body.find(f"\n\n-- {s}\n")
        for s in (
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
    ]
    ends = [e for e in ends if e >= 0]
    return (body[: min(ends)] if ends else body).rstrip("\n")


def check_golden(name: str, actual: str) -> None:
    path = GOLDEN / name
    if os.environ.get("UPDATE_GOLDEN"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(actual, encoding="utf-8", newline="\n")
    assert actual == path.read_text(encoding="utf-8"), f"{name} differs from the golden file"


# --- the timeline ---------------------------------------------------------------------

TIMELINE = [
    ("create", lambda: sales()),
    ("add a nullable column", lambda: sales(col(12, "note", "string", True, length=20))),
    ("rename it", lambda: sales(col(12, "remark", "string", True, length=20))),
    ("remove it", lambda: sales()),
    ("re-add the name with another type", lambda: sales(col(13, "note", "integer", True))),
    ("widen it", lambda: sales(col(13, "note", "bigint", True))),
]


@pytest.mark.parametrize("platform", TARGET_PLATFORMS)
def test_the_change_rules_on_a_timeline_match_the_golden_file(platform):
    dw = Warehouse(platform)
    steps = []
    for label, version in TIMELINE:
        dw.save([customer(), version()])
        steps.append(f"-- ===== {label} =====\n{dw.text(FACT_ID)}")
    check_golden(f"ddl_files_{platform}.sql", "\n".join(steps))


def test_each_step_appends_its_line_and_drops_the_lines_it_makes_wrong():
    dw = Warehouse()
    texts = []
    for _, version in TIMELINE:
        dw.save([customer(), version()])
        texts.append(dw.text(FACT_ID))
    create, added, renamed, removed, readded, widened = texts

    assert "CREATE TABLE IF NOT EXISTS core.fact_sales (" in create
    assert section(create, "Columns") == ""
    assert "ADD COLUMN IF NOT EXISTS note VARCHAR(20);" in section(added, "Columns")
    assert "RENAME COLUMN note TO remark" in section(renamed, "Renames")
    assert "ADD COLUMN IF NOT EXISTS remark VARCHAR(20);" in section(renamed, "Columns")
    # A deleted column is not dropped: every earlier line for it goes.
    assert "remark" not in removed and "note" not in removed and "DROP COLUMN" not in removed
    # Re-adding the name: an older database may still have the old column, so its type and
    # nullability are checked too.
    assert "ADD COLUMN IF NOT EXISTS note INTEGER;" in section(readded, "Columns")
    assert "ALTER COLUMN note TYPE INTEGER" in section(readded, "Types and nullability")
    assert "ALTER COLUMN note TYPE BIGINT" in section(widened, "Types and nullability")
    assert "TYPE INTEGER" not in widened  # the earlier type line went


# --- the guards per platform ----------------------------------------------------------


@pytest.mark.parametrize(
    "platform,create,add",
    [
        ("postgresql", "CREATE TABLE IF NOT EXISTS core.fact_sales", "ADD COLUMN IF NOT EXISTS"),
        ("sqlserver", "IF OBJECT_ID(N'core.fact_sales', N'U') IS NULL", "IF COL_LENGTH("),
        ("oracle", "FROM all_tables WHERE owner = 'CORE'", "FROM all_tab_columns"),
        ("snowflake", "CREATE TABLE IF NOT EXISTS core.fact_sales", "ADD COLUMN IF NOT EXISTS"),
        ("bigquery", "CREATE TABLE IF NOT EXISTS core.fact_sales", "ADD COLUMN IF NOT EXISTS"),
    ],
)
def test_every_statement_checks_the_database_first(platform, create, add):
    dw = Warehouse(platform).save([customer(), sales()])
    dw.save([customer(), sales(col(12, "note", "string", True, length=20))])
    text = dw.text(FACT_ID)
    assert create in section(text, "Table")
    assert add in section(text, "Columns")
    fks = section(text, "Foreign keys")
    expected_fk = {
        "postgresql": "FROM pg_constraint",
        "sqlserver": "FROM sys.objects",
        "oracle": "FROM all_constraints",
        "snowflake": "information_schema.table_constraints",
        "bigquery": "ADD CONSTRAINT IF NOT EXISTS",
    }[platform]
    assert expected_fk in fks


@pytest.mark.parametrize(
    "platform,guard",
    [
        ("postgresql", "DO $$"),
        ("sqlserver", "EXEC sp_rename N'core.fact_sales.note', N'remark', N'COLUMN';"),
        ("oracle", "EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales RENAME COLUMN note TO remark'"),
        ("snowflake", "EXECUTE IMMEDIATE $$"),
        ("bigquery", "IF EXISTS (SELECT 1 FROM core.INFORMATION_SCHEMA.COLUMNS"),
    ],
)
def test_a_rename_runs_only_when_the_old_name_exists_and_the_new_one_does_not(platform, guard):
    dw = Warehouse(platform).save([customer(), sales(col(12, "note", "string", True, length=20))])
    dw.save([customer(), sales(col(12, "remark", "string", True, length=20))])
    renames = section(dw.text(FACT_ID), "Renames")
    assert guard in renames
    assert renames.count("EXISTS") == 2


@pytest.mark.parametrize("platform", ["snowflake", "bigquery"])
def test_platforms_without_indexes_get_no_index_lines(platform):
    text = Warehouse(platform).save([customer(), sales()]).text(FACT_ID)
    assert "INDEX" not in text


def test_sql_server_ends_every_statement_with_go():
    text = Warehouse("sqlserver").save([customer(), sales()]).text(DIM_ID)
    assert "\nGO\n" in text
    assert "SET IDENTITY_INSERT core.dim_customer ON;" in section(text, "Unknown row")


# --- the change rules -----------------------------------------------------------------


def test_a_table_rename_comes_first_and_every_line_follows_the_new_name():
    dw = Warehouse().save([customer(), sales(col(12, "note", "string", True, length=20))])
    dw.save([customer(), sales(col(12, "note", "string", True, length=20), name="fact_orders")])
    text = dw.text(FACT_ID)

    renames = section(text, "Renames")
    assert "ALTER TABLE core.fact_sales RENAME TO fact_orders;" in renames
    assert "core.fact_sales" not in text.replace("ALTER TABLE core.fact_sales RENAME", "")
    assert "CREATE TABLE IF NOT EXISTS core.fact_orders" in text
    # Its constraint and index names follow, renamed where the old name exists.
    assert "RENAME CONSTRAINT fk_fact_sales_customer_key TO fk_fact_orders_customer_key" in section(
        text, "Foreign keys"
    )
    assert (
        "ALTER INDEX core.ix_fact_sales_customer_key RENAME TO ix_fact_orders_customer_key"
        in section(text, "Indexes")
    )


def test_a_rename_chain_is_merged_and_renaming_back_undoes_it():
    dw = Warehouse().save([customer(), sales(col(12, "a", "integer", True))])
    dw.save([customer(), sales(col(12, "b", "integer", True))])
    dw.save([customer(), sales(col(12, "c", "integer", True))])
    renames = section(dw.text(FACT_ID), "Renames")
    assert "RENAME COLUMN a TO c" in renames and "RENAME COLUMN b TO c" in renames
    assert "TO b" not in renames

    dw.save([customer(), sales(col(12, "a", "integer", True))])
    renames = section(dw.text(FACT_ID), "Renames")
    assert "RENAME COLUMN b TO a" in renames and "RENAME COLUMN c TO a" in renames
    assert "RENAME COLUMN a TO" not in renames


@pytest.mark.parametrize(
    "platform,how",
    [
        ("oracle", "Data Pump (REMAP_SCHEMA=core:dw_core)"),
        ("bigquery", "CREATE TABLE dw_core.fact_sales COPY core.fact_sales"),
    ],
)
def test_a_schema_rename_oracle_and_bigquery_cannot_run_says_what_to_do_by_hand(platform, how):
    dw = Warehouse(platform).save([customer(), sales()])
    dw.save([customer(), sales()], schemas={**SCHEMAS, "core": "dw_core"})
    renames = section(dw.text(FACT_ID), "Renames")
    assert renames.startswith("-- fact_sales was in ")
    assert "By hand, before running this file" in renames and how in renames
    assert "Otherwise this file creates an empty dw_core.fact_sales." in renames


def test_bigquery_says_how_to_make_a_column_required_by_hand():
    dw = Warehouse("bigquery").save([customer(), sales(col(12, "note", "string", True))])
    dw.save([customer(), sales(col(12, "note", "string", False))])
    nullability = section(dw.text(FACT_ID), "Types and nullability")
    assert "BigQuery cannot make note required on an existing table, so it" in nullability
    assert "By hand, once it has no empty values: recreate the table" in nullability


def test_each_file_names_the_files_it_needs_first():
    other = customer(id=uuid.UUID(int=101), name="dim_client")
    both = sales(col(14, "client_key", "bigint", role="fk", ref=other.id))
    dw = Warehouse().save([customer(), other, both, calendar()])
    assert (
        "-- Run first: core/dim_client.sql, core/dim_customer.sql "
        "(or run run-all.sql, which runs every file in order)." in dw.text(FACT_ID).split("\n")
    )
    assert (
        "-- Needs no other file first; run-all.sql runs every file in a safe order."
        in dw.text(DIM_ID).split("\n")[:3]
    )


def test_a_layer_schema_rename_comes_first_in_renames():
    dw = Warehouse().save([customer(), sales()])
    dw.save([customer(), sales()], schemas={**SCHEMAS, "core": "dw_core"})
    text = dw.text(FACT_ID)
    renames = section(text, "Renames")
    assert "ALTER SCHEMA core RENAME TO dw_core;" in renames
    assert "CREATE TABLE IF NOT EXISTS dw_core.fact_sales" in text
    assert "REFERENCES dw_core.dim_customer" in text


def test_a_removed_foreign_key_and_index_are_dropped_and_their_adds_go():
    dw = Warehouse().save([customer(), sales()])
    dw.save([customer(), sales(fk=False, indexes=[])])
    text = dw.text(FACT_ID)

    fks = section(text, "Foreign keys")
    assert "ADD CONSTRAINT" not in fks
    assert (
        "ALTER TABLE core.fact_sales DROP CONSTRAINT IF EXISTS fk_fact_sales_customer_key;" in fks
    )
    indexes = section(text, "Indexes")
    assert indexes == "DROP INDEX IF EXISTS core.ix_fact_sales_customer_key;"

    # Added back: the drop checks where the key points, so a database that has it keeps it.
    dw.save([customer(), sales()])
    fks = section(dw.text(FACT_ID), "Foreign keys")
    assert "confrelid IS DISTINCT FROM to_regclass('core.dim_customer')" in fks
    assert fks.index("DROP CONSTRAINT") < fks.index("ADD CONSTRAINT")
    assert section(dw.text(FACT_ID), "Indexes").startswith("CREATE INDEX IF NOT EXISTS")


def test_a_foreign_key_pointing_elsewhere_drops_the_old_one_first():
    other = customer(id=uuid.UUID(int=101), name="dim_client")
    moved = sales()
    moved = dataclasses.replace(
        moved,
        columns=[
            dataclasses.replace(moved.columns[0], references_table_id=other.id),
            *moved.columns[1:],
        ],
    )
    dw = Warehouse().save([customer(), other, sales()])
    dw.save([customer(), other, moved])
    fks = section(dw.text(FACT_ID), "Foreign keys")
    assert fks.count("ADD CONSTRAINT") == 1
    assert "REFERENCES core.dim_client (customer_key)" in fks
    assert fks.index("DROP CONSTRAINT") < fks.index("ADD CONSTRAINT")


def test_changed_unknown_row_values_update_the_row_where_they_differ():
    dw = Warehouse().save([customer(), sales()])
    dw.save([customer(unknown_member={"surrogate_key": -1, "defaults": {"name": "N/A"}}), sales()])
    unknown = section(dw.text(DIM_ID), "Unknown row")
    assert "SELECT -1, 'N/A'" in unknown  # the insert carries the current values
    assert (
        "UPDATE core.dim_customer SET name = 'N/A'\n"
        "WHERE customer_key = -1 AND (name IS DISTINCT FROM 'N/A');" in unknown
    )

    dw.save([customer(unknown_member={"surrogate_key": -1, "defaults": {"name": "None"}}), sales()])
    unknown = section(dw.text(DIM_ID), "Unknown row")
    assert unknown.count("UPDATE") == 1 and "'N/A'" not in unknown


def test_a_not_null_column_is_added_nullable_filled_then_set_not_null():
    dw = Warehouse().save([customer(), sales()])
    region = col(3, "region", "string", length=10)
    dw.save([customer(columns=[*customer().columns, region]), sales()])
    text = dw.text(DIM_ID)
    assert section(text, "Columns") == (
        "ALTER TABLE core.dim_customer ADD COLUMN IF NOT EXISTS region VARCHAR(10);"
    )
    unknown = section(text, "Unknown row")
    assert "UPDATE core.dim_customer SET region = 'Unknown'" in unknown
    assert "region IS NULL;" in unknown
    not_null = section(text, "Not null")
    assert "is_nullable = 'YES'" in not_null
    assert "ALTER TABLE core.dim_customer ALTER COLUMN region SET NOT NULL;" in not_null
    assert text.index("-- Unknown row") < text.index("-- Not null") < text.index("-- Comments")
    # A fresh database: the CREATE has it NOT NULL already, so the three steps do nothing.
    assert "region VARCHAR(10) NOT NULL" in section(text, "Table")


def test_a_nullable_column_gets_no_not_null_step():
    dw = Warehouse().save([customer(), sales()])
    dw.save([customer(), sales(col(12, "note", "string", True, length=20))])
    assert section(dw.text(FACT_ID), "Not null") == ""


@pytest.mark.parametrize("platform", TARGET_PLATFORMS)
def test_a_date_column_added_to_the_date_rows_is_set_not_null_after_them(platform):
    dw = Warehouse(platform).save([calendar()])
    dw.save([calendar(col(33, "day_name", "string", length=12))])
    text = dw.text(DATE_ID)
    assert "day_name" in section(text, "Rows")
    expected = "stays nullable" if platform == "bigquery" else "NOT NULL"
    assert expected in section(text, "Not null")
    assert "NOT NULL" not in section(text, "Columns")


@pytest.mark.parametrize(
    "platform,drop",
    [
        ("postgresql", "DROP CONSTRAINT %I CASCADE"),
        ("sqlserver", "FROM sys.foreign_keys f"),
        ("oracle", "DROP PRIMARY KEY CASCADE"),
        ("snowflake", "DROP PRIMARY KEY CASCADE"),
    ],
)
def test_a_key_change_drops_the_foreign_keys_that_point_to_it_first(platform, drop):
    dw = Warehouse(platform).save([customer(), sales()])
    moved = col(5, "alt_key", "bigint", role="sk")
    dw.save([customer(columns=[*customer().columns[1:], moved]), sales()])
    fks = section(dw.text(DIM_ID), "Foreign keys")
    assert drop in fks
    assert "their tables'\n-- files add them back" in fks
    # The fact's file adds its key back, now pointing to the new key.
    assert "(alt_key)" in section(dw.text(FACT_ID), "Foreign keys")


def test_descriptions_become_comments_and_a_change_replaces_the_earlier_one():
    dw = Warehouse().save([customer(), sales()])
    assert section(dw.text(DIM_ID), "Comments") == (
        "COMMENT ON TABLE core.dim_customer IS 'Customers';\n\n"
        "COMMENT ON COLUMN core.dim_customer.name IS 'The customer''s name';"
    )
    dw.save([customer(description=""), sales()])
    comments = section(dw.text(DIM_ID), "Comments")
    assert "COMMENT ON TABLE core.dim_customer IS NULL;" in comments
    assert comments.count("COMMENT ON TABLE") == 1


def test_a_deleted_table_loses_its_file():
    dw = Warehouse().save([customer(), sales()])
    dw.save([customer()])
    assert FACT_ID not in dw.files


def test_a_reset_rebuilds_the_files_without_change_lines():
    dw = Warehouse().save([customer(), sales(col(12, "a", "integer", True))])
    dw.save([customer(), sales(col(12, "b", "bigint"), name="fact_orders", fk=False)])
    assert section(dw.text(FACT_ID), "Renames")

    dw.save([customer(), sales(col(12, "b", "bigint"), name="fact_orders", fk=False)], reset=True)
    text = dw.text(FACT_ID)
    for changes in ("Renames", "Columns", "Types and nullability"):
        assert section(text, changes) == ""
    assert "DROP" not in text
    assert "b BIGINT NOT NULL" in section(text, "Table")


# --- generated rows ---------------------------------------------------------------------


def test_the_date_dimension_inserts_its_missing_days_in_batches():
    dw = Warehouse().save([calendar()])
    rows = section(dw.text(DATE_ID), "Rows")
    assert rows.count("INSERT INTO core.dim_date") == 1  # 366 days of 2024
    assert "(20240229, DATE '2024-02-29', FALSE)" in rows
    assert "WHERE NOT EXISTS (SELECT 1 FROM core.dim_date d WHERE d.date_key = v.date_key);" in rows
    assert "SELECT -1, DATE '1900-01-01', FALSE" in section(dw.text(DATE_ID), "Unknown row")

    dw.save([calendar()], dates=DateDimension(start_year=2024, end_year=2025))
    rows = section(dw.text(DATE_ID), "Rows")
    assert rows.count("INSERT INTO") == 2 and "UPDATE" not in rows  # 731 days, 500 a batch


def test_a_new_weekend_updates_the_days_where_the_flag_differs():
    dw = Warehouse().save([calendar()])
    dw.save(
        [calendar()], dates=DateDimension(start_year=2024, end_year=2024, weekend_days=("friday",))
    )
    rows = section(dw.text(DATE_ID), "Rows")
    assert "UPDATE core.dim_date AS d SET is_weekend = v.is_weekend" in rows
    assert "d.is_weekend IS DISTINCT FROM v.is_weekend" in rows


@pytest.mark.parametrize("platform", TARGET_PLATFORMS)
def test_every_platform_renders_the_date_rows(platform):
    dw = Warehouse(platform).save([calendar()])
    dw.save(
        [calendar()], dates=DateDimension(start_year=2024, end_year=2024, weekend_days=("friday",))
    )
    rows = section(dw.text(DATE_ID), "Rows")
    assert "20241231" in rows
    assert {"oracle": "FROM dual", "bigquery": "STRUCT("}.get(platform, "(VALUES") in rows


# --- run order --------------------------------------------------------------------------


def test_run_all_joins_the_files_in_a_safe_order():
    stage = DdlTable(
        uuid.UUID(int=1000), "staging", "stg_orders", "staging", [col(90, "id", "bigint")]
    )
    bridge = DdlTable(
        BRIDGE_ID,
        "core",
        "bridge_a",
        "bridge",
        [
            col(40, "bridge_a_group_key", "bigint", role="sk"),
            col(41, "customer_key", "bigint", role="fk", ref=DIM_ID),
        ],
    )
    mart = DdlTable(
        uuid.UUID(int=2000), "mart", "dim_a", "dimension", [col(95, "a_key", "bigint", role="sk")]
    )
    snowflaked = customer(id=uuid.UUID(int=99), name="dim_z")
    outer = customer(
        id=uuid.UUID(int=98),
        name="dim_a",
        columns=[
            col(96, "a_key", "bigint", role="sk"),
            col(97, "z_key", "bigint", role="fk", ref=snowflaked.id),
        ],
    )
    dw = Warehouse().save([mart, sales(), bridge, calendar(), outer, customer(), stage, snowflaked])

    joined = dw.run_all()
    order = [line.split(" ")[2] for line in joined.splitlines() if line.startswith("-- ===== ")]
    assert order == [
        "staging/stg_orders.sql",
        "core/dim_customer.sql",
        "core/dim_date.sql",
        "core/dim_z.sql",
        "core/dim_a.sql",  # after the dimension its key points to
        "core/bridge_a.sql",
        "core/fact_sales.sql",
        "mart/dim_a.sql",
    ]
    assert joined.startswith("-- run-all · DAWAM DDL for PostgreSQL")
    assert dw.text(FACT_ID) in joined


# --- every version runs on PostgreSQL, SQL Server and Oracle ---------------------------


def versions(core: str = "core", renamed: str = "dw_core") -> list[Version]:
    """A model through every kind of change, version by version. ``renamed`` is the Core
    schema's name in the last version (Oracle cannot rename a schema, so it keeps ``core``)."""
    schemas = {**SCHEMAS, "core": core}
    note = col(12, "note", "string", True, length=20)
    v1_customer = customer(
        columns=[*customer().columns, col(3, "segment", "string", True, length=10)],
        unknown_member={"surrogate_key": -1, "defaults": {"name": "N/A"}},
    )
    # NOT NULL columns added to tables with rows: the unknown row, the dates, the minutes.
    v2_customer = customer(
        columns=[*v1_customer.columns, col(4, "region", "string", length=10)],
        unknown_member=v1_customer.unknown_member,
    )
    days = calendar(col(33, "day_name", "string", length=12))
    minutes = clock(col(62, "am_pm", "string", length=2))
    longer = DateDimension(start_year=2024, end_year=2025)
    friday = DateDimension(start_year=2024, end_year=2025, weekend_days=("friday",))
    bigger = col(11, "qty", "bigint", role="measure")
    v4_sales = sales(
        col(13, "note", "integer", True),
        name="fact_orders",
        indexes=[DdlIndex(uuid.UUID(int=51), [uuid.UUID(int=11), uuid.UUID(int=10)])],
        description="Orders",
    )
    v4_sales = dataclasses.replace(
        v4_sales, columns=[v4_sales.columns[0], bigger, *v4_sales.columns[2:]]
    )
    v5_sales = dataclasses.replace(
        v4_sales,
        columns=[
            v4_sales.columns[0],
            dataclasses.replace(bigger, is_nullable=True),
            *v4_sales.columns[2:],
        ],
    )
    return [
        ([customer(), sales(), calendar(), clock()], schemas, DATES),
        ([v1_customer, sales(note), calendar(), clock()], schemas, longer),
        (
            [
                v2_customer,
                sales(
                    col(12, "remark", "string", True, length=20),
                    name="fact_orders",
                    description="Orders",
                ),
                days,
                minutes,
            ],
            schemas,
            longer,
        ),
        (
            [
                v2_customer,
                sales(name="fact_orders", fk=False, indexes=[], description="Orders"),
                days,
                minutes,
            ],
            schemas,
            friday,
        ),
        ([v2_customer, v4_sales, days, minutes], schemas, friday),
        ([v2_customer, v5_sales, days, minutes], {**schemas, "core": renamed}, friday),
    ]


def key_versions(core: str = "core") -> list[Version]:
    """A dimension's primary key moving to another column while a fact's foreign key points
    to it."""

    def keyed(alt: bool) -> DdlTable:
        return customer(
            columns=[
                col(1, "customer_key", "bigint", role="attribute" if alt else "sk"),
                col(5, "alt_key", "bigint", role="sk" if alt else "attribute"),
                col(2, "name", "string", length=20),
            ],
            unknown_member=None,
        )

    schemas = {**SCHEMAS, "core": core}
    return [([keyed(False), sales()], schemas, DATES), ([keyed(True), sales()], schemas, DATES)]


def scripts(platform: str, timeline: list[Version]) -> list[str]:
    dw = Warehouse(platform)
    return [dw.save(tables, schemas, dates).run_all() for tables, schemas, dates in timeline]


class Database:
    """A database the files run on, and its catalog and rows as comparable lists."""

    columns: str
    """``(schema, table, column, ...)`` of every column."""
    comments: str
    """``(schema, table, column or NULL, comment)`` of every comment."""
    catalog: Sequence[str] = ()
    """The keys and indexes, with names the database makes up left out."""

    def reset(self) -> None:
        raise NotImplementedError

    def run(self, script: str) -> None:
        raise NotImplementedError

    def query(self, sql: str) -> list[tuple]:
        raise NotImplementedError

    def quote(self, name: str) -> str:
        return f'"{name}"'

    def rows(self, sql: str) -> list[tuple]:
        return sorted((tuple(r) for r in self.query(sql)), key=repr)

    def snapshot(self, model: set | None = None) -> list:
        """The schema and rows, limited to ``model``'s columns when given: an older database
        keeps the columns the model deleted (they are never dropped)."""
        columns, comments = self.rows(self.columns), self.rows(self.comments)
        if model is not None:
            columns = [c for c in columns if c[:3] in model]
            comments = [c for c in comments if c[2] is None or c[:3] in model]
        shot: list = [columns, comments, *(self.rows(q) for q in self.catalog)]
        kept: dict[tuple, list[str]] = {}
        for schema, table, column, *_ in columns:
            kept.setdefault((schema, table), []).append(column)
        for (schema, table), names in sorted(kept.items()):
            listed = ", ".join(self.quote(n) for n in sorted(names))
            table_sql = f"{self.quote(schema)}.{self.quote(table)}"
            shot.append((schema, table, self.rows(f"SELECT {listed} FROM {table_sql}")))
        return shot


def assert_converges(db: Database, files: list[str]) -> None:
    """Each version's files, run on an empty database, on the first version and on the one
    before, end with the schema a fresh install has; running them again changes nothing."""
    for target, script in enumerate(files):
        db.reset()
        db.run(script)
        expected = db.snapshot()
        model = {c[:3] for c in expected[0]}
        starts = {None, 0, target - 1} - {-1}
        for start in sorted(starts, key=lambda s: -1 if s is None else s):
            db.reset()
            if start is not None:
                db.run(files[start])
            db.run(script)
            assert db.snapshot(model) == expected, f"version {start} to {target}"
            before = db.snapshot()
            db.run(script)
            assert db.snapshot() == before, f"rerunning version {target}"


class Postgres(Database):
    columns = """SELECT table_schema, table_name, column_name, data_type,
                        character_maximum_length, numeric_precision, is_nullable
                 FROM information_schema.columns WHERE table_schema IN ('core', 'dw_core')"""
    comments = """SELECT n.nspname, c.relname, a.attname, col_description(c.oid, a.attnum)
                  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0
                  WHERE c.relkind = 'r' AND n.nspname IN ('core', 'dw_core')
                    AND col_description(c.oid, a.attnum) IS NOT NULL
                  UNION ALL
                  SELECT n.nspname, c.relname, NULL, obj_description(c.oid, 'pg_class')
                  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                  WHERE c.relkind = 'r' AND n.nspname IN ('core', 'dw_core')
                    AND obj_description(c.oid, 'pg_class') IS NOT NULL"""
    catalog = (
        """SELECT conrelid::regclass::text, CASE WHEN contype = 'p' THEN '' ELSE conname END,
                  pg_get_constraintdef(oid)
           FROM pg_constraint WHERE connamespace::regnamespace::text IN ('core', 'dw_core')""",
        """SELECT i.indexrelid::regclass::text, pg_get_indexdef(i.indexrelid)
           FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid
           WHERE c.relnamespace::regnamespace::text IN ('core', 'dw_core')
             AND NOT i.indisprimary""",
    )

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn

    def reset(self) -> None:
        self.conn.execute(
            "DROP SCHEMA IF EXISTS core CASCADE; DROP SCHEMA IF EXISTS dw_core CASCADE"
        )

    def run(self, script: str) -> None:
        self.conn.execute(script)  # type: ignore[arg-type]

    def query(self, sql: str) -> list[tuple]:
        return self.conn.execute(sql).fetchall()  # type: ignore[arg-type]


@pytest.fixture
def postgres_db(fresh_database_url: str):
    url = sa.make_url(fresh_database_url)
    with psycopg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        dbname=url.database,
        autocommit=True,
    ) as conn:
        yield Postgres(conn)


def test_postgresql_runs_any_version_on_any_older_database_to_the_same_schema(postgres_db):
    assert_converges(postgres_db, scripts("postgresql", versions()))


def test_postgresql_moves_a_primary_key_other_tables_point_to(postgres_db):
    assert_converges(postgres_db, scripts("postgresql", key_versions()))


class SqlServer(Database):
    _in = "IN ('core', 'dw_core')"
    columns = f"""SELECT TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE,
                         CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, NUMERIC_SCALE, IS_NULLABLE
                  FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA {_in}"""
    comments = f"""SELECT OBJECT_SCHEMA_NAME(major_id), OBJECT_NAME(major_id),
                          CASE WHEN minor_id = 0 THEN NULL ELSE COL_NAME(major_id, minor_id) END,
                          CAST(value AS NVARCHAR(4000))
                   FROM sys.extended_properties
                   WHERE class = 1 AND name = N'MS_Description'
                     AND OBJECT_SCHEMA_NAME(major_id) {_in}"""
    catalog = (
        f"""SELECT OBJECT_SCHEMA_NAME(k.parent_object_id), OBJECT_NAME(k.parent_object_id),
                   STRING_AGG(c.name, ',') WITHIN GROUP (ORDER BY ic.key_ordinal)
            FROM sys.key_constraints k
            JOIN sys.index_columns ic
              ON ic.object_id = k.parent_object_id AND ic.index_id = k.unique_index_id
            JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
            WHERE k.type = 'PK' AND OBJECT_SCHEMA_NAME(k.parent_object_id) {_in}
            GROUP BY k.parent_object_id""",
        f"""SELECT OBJECT_SCHEMA_NAME(f.parent_object_id), OBJECT_NAME(f.parent_object_id),
                   f.name, COL_NAME(fc.parent_object_id, fc.parent_column_id),
                   OBJECT_SCHEMA_NAME(f.referenced_object_id),
                   OBJECT_NAME(f.referenced_object_id),
                   COL_NAME(fc.referenced_object_id, fc.referenced_column_id)
            FROM sys.foreign_keys f
            JOIN sys.foreign_key_columns fc ON fc.constraint_object_id = f.object_id
            WHERE OBJECT_SCHEMA_NAME(f.parent_object_id) {_in}""",
        f"""SELECT OBJECT_SCHEMA_NAME(i.object_id), OBJECT_NAME(i.object_id), i.name,
                   STRING_AGG(COL_NAME(ic.object_id, ic.column_id), ',')
                       WITHIN GROUP (ORDER BY ic.key_ordinal)
            FROM sys.indexes i
            JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
            WHERE i.is_primary_key = 0 AND OBJECT_SCHEMA_NAME(i.object_id) {_in}
              AND OBJECTPROPERTY(i.object_id, 'IsUserTable') = 1
            GROUP BY i.object_id, i.name""",
    )

    def __init__(self, container) -> None:
        self.host = container.get_container_host_ip()
        self.port = str(container.get_exposed_port(container.port))
        self.name = f"ddl_{uuid.uuid4().hex[:8]}"
        self.conn = None

    def connect(self, database: str):
        return pymssql.connect(
            server=self.host,
            port=self.port,
            user=SQLSERVER_ADMIN[0],
            password=SQLSERVER_ADMIN[1],
            database=database,
            charset="UTF-8",
            autocommit=True,
        )

    def drop(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None
        with self.connect("master") as admin:
            admin.cursor().execute(
                f"IF DB_ID('{self.name}') IS NOT NULL BEGIN"
                f" ALTER DATABASE [{self.name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE;"
                f" DROP DATABASE [{self.name}] END"
            )

    def reset(self) -> None:
        self.drop()
        with self.connect("master") as admin:
            admin.cursor().execute(f"CREATE DATABASE [{self.name}]")
        self.conn = self.connect(self.name)

    def run(self, script: str) -> None:
        cursor = self.conn.cursor()  # type: ignore[union-attr]
        for batch in re.split(r"(?m)^GO$", script):
            if any(line.strip() and not line.startswith("--") for line in batch.splitlines()):
                cursor.execute(batch)

    def query(self, sql: str) -> list[tuple]:
        cursor = self.conn.cursor()  # type: ignore[union-attr]
        cursor.execute(sql)
        return cursor.fetchall()

    def quote(self, name: str) -> str:
        return f"[{name}]"


@pytest.fixture
def sqlserver_db(sqlserver):
    db = SqlServer(sqlserver)
    try:
        yield db
    finally:
        db.drop()


def test_sql_server_runs_any_version_on_any_older_database_to_the_same_schema(sqlserver_db):
    assert_converges(sqlserver_db, scripts("sqlserver", versions()))


def test_sql_server_moves_a_primary_key_other_tables_point_to(sqlserver_db):
    assert_converges(sqlserver_db, scripts("sqlserver", key_versions()))


ORACLE_CORE = "dawam_ddl"
"""Oracle's Core schema in these tests: the sample source in the same container has CORE."""


class Oracle(Database):
    _in = f"IN ('{ORACLE_CORE.upper()}')"
    columns = f"""SELECT owner, table_name, column_name, data_type, char_length,
                         data_precision, data_scale, nullable
                  FROM all_tab_columns WHERE owner {_in}"""
    comments = f"""SELECT owner, table_name, CAST(NULL AS VARCHAR2(128)), comments
                   FROM all_tab_comments
                   WHERE owner {_in} AND table_type = 'TABLE' AND comments IS NOT NULL
                   UNION ALL
                   SELECT owner, table_name, column_name, comments FROM all_col_comments
                   WHERE owner {_in} AND comments IS NOT NULL"""
    catalog = (
        f"""SELECT c.owner, c.table_name,
                   LISTAGG(cc.column_name, ',') WITHIN GROUP (ORDER BY cc.position)
            FROM all_constraints c
            JOIN all_cons_columns cc
              ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
            WHERE c.constraint_type = 'P' AND c.owner {_in}
            GROUP BY c.owner, c.table_name""",
        f"""SELECT c.owner, c.table_name, c.constraint_name, cc.column_name,
                   r.owner, r.table_name, rc.column_name
            FROM all_constraints c
            JOIN all_cons_columns cc
              ON cc.owner = c.owner AND cc.constraint_name = c.constraint_name
            JOIN all_constraints r
              ON r.owner = c.r_owner AND r.constraint_name = c.r_constraint_name
            JOIN all_cons_columns rc
              ON rc.owner = r.owner AND rc.constraint_name = r.constraint_name
            WHERE c.constraint_type = 'R' AND c.owner {_in}""",
        f"""SELECT i.owner, i.table_name, i.index_name,
                   LISTAGG(ic.column_name, ',') WITHIN GROUP (ORDER BY ic.column_position)
            FROM all_indexes i
            JOIN all_ind_columns ic
              ON ic.index_owner = i.owner AND ic.index_name = i.index_name
            WHERE i.owner {_in} AND NOT EXISTS (
                SELECT 1 FROM all_constraints c
                WHERE c.owner = i.owner AND c.index_name = i.index_name
                  AND c.constraint_type = 'P')
            GROUP BY i.owner, i.table_name, i.index_name""",
    )

    def __init__(self, conn) -> None:
        self.conn = conn

    def reset(self) -> None:
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT COUNT(*) FROM all_users WHERE username = :name", name=ORACLE_CORE.upper()
        )
        if cursor.fetchone()[0]:
            cursor.execute(f"DROP USER {ORACLE_CORE} CASCADE")
        cursor.execute(f"CREATE USER {ORACLE_CORE} NO AUTHENTICATION QUOTA UNLIMITED ON users")

    def run(self, script: str) -> None:
        cursor = self.conn.cursor()
        for statement in oracle_statements(script):
            cursor.execute(statement)

    def query(self, sql: str) -> list[tuple]:
        cursor = self.conn.cursor()
        cursor.execute(sql)
        return cursor.fetchall()


def oracle_statements(script: str) -> list[str]:
    """The script's statements as SQL*Plus reads them: a PL/SQL block runs to its ``/`` line,
    any other statement to the ``;`` that ends a line."""
    out: list[str] = []
    current: list[str] = []
    block = False
    for line in script.replace("\r\n", "\n").split("\n"):
        if not current and (not line.strip() or line.startswith("--")):
            continue
        if not current:
            block = line.split(" ")[0] in ("DECLARE", "BEGIN")
        if block and line == "/":
            out.append("\n".join(current))
            current = []
            continue
        current.append(line)
        if not block and line.rstrip().endswith(";"):
            out.append("\n".join(current).rstrip().rstrip(";"))
            current = []
    assert not current, "a statement without its end"
    return out


@pytest.fixture
def oracle_db(oracle):
    with oracle_connect(oracle) as conn:
        conn.autocommit = True
        db = Oracle(conn)
        try:
            yield db
        finally:
            conn.cursor().execute(
                f"BEGIN EXECUTE IMMEDIATE 'DROP USER {ORACLE_CORE} CASCADE'; "
                "EXCEPTION WHEN OTHERS THEN NULL; END;"
            )


@pytest.mark.oracle
def test_oracle_runs_any_version_on_any_older_database_to_the_same_schema(oracle_db):
    # Oracle cannot rename a schema (the file says what to do by hand), so the Core schema
    # keeps its name.
    timeline = versions(ORACLE_CORE, ORACLE_CORE)
    assert_converges(oracle_db, scripts("oracle", timeline))


@pytest.mark.oracle
def test_oracle_moves_a_primary_key_other_tables_point_to(oracle_db):
    assert_converges(oracle_db, scripts("oracle", key_versions(ORACLE_CORE)))
