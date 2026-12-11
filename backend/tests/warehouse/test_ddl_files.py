"""The DDL files (spec §6.9, ADR 0016): the pure builder on a timeline of model changes, per
platform with golden files, the change rules one by one, the run order, and PostgreSQL running
every version of the files on databases at different starting points."""

from __future__ import annotations

import dataclasses
import os
import uuid
from collections.abc import Sequence
from pathlib import Path

import psycopg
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

GOLDEN = Path(__file__).parent / "golden"
SCHEMAS = {"staging": "stg", "core": "core", "mart": "mart"}
DATES = DateDimension(start_year=2024, end_year=2024)


def col(n: int, name: str, kind: str, nullable=False, role="attribute", ref=None, desc="", **t):
    return DdlColumn(name, {"type": kind, **t}, nullable, role, ref, desc, uuid.UUID(int=n))


DIM_ID, FACT_ID, DATE_ID, BRIDGE_ID = (uuid.UUID(int=n) for n in (100, 200, 300, 400))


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


def calendar() -> DdlTable:
    return DdlTable(
        DATE_ID,
        "core",
        "dim_date",
        "generated",
        [
            col(30, "date_key", "integer", role="sk"),
            col(31, "full_date", "date"),
            col(32, "is_weekend", "boolean"),
        ],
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


def test_a_column_added_to_a_dimension_fills_the_unknown_row_where_empty():
    dw = Warehouse().save([customer(), sales()])
    region = col(3, "region", "string", length=10)
    dw.save([customer(columns=[*customer().columns, region]), sales()])
    unknown = section(dw.text(DIM_ID), "Unknown row")
    assert "UPDATE core.dim_customer SET region = 'Unknown'" in unknown
    assert "region IS NULL;" in unknown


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


# --- PostgreSQL runs every version ------------------------------------------------------


def versions() -> list[tuple[list[DdlTable], dict, DateDimension]]:
    """A model through every kind of change, version by version."""
    note = col(12, "note", "string", True, length=20)
    v1_customer = customer(
        columns=[*customer().columns, col(3, "segment", "string", True, length=10)],
        unknown_member={"surrogate_key": -1, "defaults": {"name": "N/A"}},
    )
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
        ([customer(), sales(), calendar()], SCHEMAS, DATES),
        ([v1_customer, sales(note), calendar()], SCHEMAS, longer),
        (
            [
                v1_customer,
                sales(
                    col(12, "remark", "string", True, length=20),
                    name="fact_orders",
                    description="Orders",
                ),
                calendar(),
            ],
            SCHEMAS,
            longer,
        ),
        (
            [
                v1_customer,
                sales(name="fact_orders", fk=False, indexes=[], description="Orders"),
                calendar(),
            ],
            SCHEMAS,
            friday,
        ),
        ([v1_customer, v4_sales, calendar()], SCHEMAS, friday),
        ([v1_customer, v5_sales, calendar()], {**SCHEMAS, "core": "dw_core"}, friday),
    ]


def scripts() -> list[str]:
    dw = Warehouse()
    out = []
    for tables, schemas, dates in versions():
        out.append(dw.save(tables, schemas, dates).run_all())
    return out


SNAPSHOT = [
    """SELECT table_schema, table_name, column_name, data_type, character_maximum_length,
              numeric_precision, is_nullable
       FROM information_schema.columns WHERE table_schema IN ('core', 'dw_core')""",
    """SELECT conrelid::regclass::text, CASE WHEN contype = 'p' THEN '' ELSE conname END,
              pg_get_constraintdef(oid)
       FROM pg_constraint WHERE connamespace::regnamespace::text IN ('core', 'dw_core')""",
    """SELECT i.indexrelid::regclass::text, pg_get_indexdef(i.indexrelid)
       FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid
       WHERE c.relnamespace::regnamespace::text IN ('core', 'dw_core') AND NOT i.indisprimary""",
    """SELECT c.oid::regclass::text, a.attname, col_description(c.oid, a.attnum),
              obj_description(c.oid, 'pg_class')
       FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0
       WHERE c.relkind = 'r' AND c.relnamespace::regnamespace::text IN ('core', 'dw_core')""",
]


def snapshot(conn: psycopg.Connection, model: set | None = None) -> list:
    """The schema and rows, limited to ``model``'s columns when given: an older database keeps
    the columns the model deleted (they are never dropped)."""
    columns, *rest = [sorted(conn.execute(q).fetchall(), key=repr) for q in SNAPSHOT]
    if model is not None:
        columns = [c for c in columns if (c[0], c[1], c[2]) in model]
        rest[2] = [c for c in rest[2] if (*c[0].split("."), c[1]) in model]
    shot = [columns, *rest]
    kept: dict[str, list[str]] = {}
    for schema, table, column, *_ in columns:
        kept.setdefault(f"{schema}.{table}", []).append(column)
    for name, names in sorted(kept.items()):
        row = ", ".join(f"'{n}', t.{n}" for n in sorted(names))
        rows = conn.execute(
            f"SELECT count(*), md5(string_agg(json_build_object({row})::text, '|' "
            f"ORDER BY json_build_object({row})::text)) FROM {name} t"
        ).fetchone()
        shot.append((name, rows))
    return shot


def model_columns(shot: list) -> set:
    return {(c[0], c[1], c[2]) for c in shot[0]}


def test_postgresql_runs_any_version_on_any_older_database_to_the_same_schema(
    fresh_database_url: str,
):
    url = sa.make_url(fresh_database_url)
    files = scripts()

    def connect() -> psycopg.Connection:
        return psycopg.connect(
            host=url.host,
            port=url.port,
            user=url.username,
            password=url.password,
            dbname=url.database,
            autocommit=True,
        )

    with connect() as conn:

        def reset() -> None:
            conn.execute(
                "DROP SCHEMA IF EXISTS core CASCADE; DROP SCHEMA IF EXISTS dw_core CASCADE"
            )

        def run(script: str) -> None:
            conn.execute(script)  # type: ignore[arg-type]

        for target, script in enumerate(files):
            reset()
            run(script)
            expected = snapshot(conn)
            starts = {None, 0, target - 1} - {-1}
            for start in sorted(starts, key=lambda s: -1 if s is None else s):
                reset()
                if start is not None:
                    run(files[start])
                run(script)
                model = model_columns(expected)
                assert snapshot(conn, model) == expected, f"version {start} to {target}"
                before = snapshot(conn)
                run(script)
                assert snapshot(conn) == before, f"rerunning version {target}"
