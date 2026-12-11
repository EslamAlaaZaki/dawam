"""DDL (spec §6.9, story 97, ADR 0016): the SQL atoms (types, identifiers, literals), then the
endpoints that list, download, zip and reset the per-table DDL files, kept up to date with the
model in the same save. The files themselves are tested in ``test_ddl_files``."""

from __future__ import annotations

import io
import uuid
import zipfile

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.warehouse import DDL_RESET_JOB, TARGET_PLATFORMS
from dawam.modules.warehouse.ddl import DdlColumn, DdlTable, ident, index_name, translate_type
from dawam.modules.warehouse.model_service import NEUTRAL_TYPES
from dawam.modules.warehouse.tables import DdlFileRecord, DwColumnRecord
from tests.roles import RoleClients
from tests.warehouse.test_core_mart_model import base, column, dimension, fact
from tests.warehouse.test_ddl_files import DATES, SCHEMAS, Warehouse, section

# --- type translation -----------------------------------------------------------------

# neutral type -> expected per platform: postgresql, sqlserver, oracle, snowflake, bigquery
TYPE_TABLE = [
    ({"type": "smallint"}, ("SMALLINT", "SMALLINT", "NUMBER(5)", "SMALLINT", "INT64")),
    ({"type": "integer"}, ("INTEGER", "INT", "NUMBER(10)", "INTEGER", "INT64")),
    ({"type": "bigint"}, ("BIGINT", "BIGINT", "NUMBER(19)", "BIGINT", "INT64")),
    (
        {"type": "decimal", "precision": 12, "scale": 2},
        ("NUMERIC(12,2)", "DECIMAL(12,2)", "NUMBER(12,2)", "NUMBER(12,2)", "NUMERIC(12,2)"),
    ),
    ({"type": "decimal"}, ("NUMERIC", "DECIMAL(38,10)", "NUMBER", "NUMBER(38,0)", "NUMERIC")),
    (
        {"type": "decimal", "precision": 38, "scale": 20},
        ("NUMERIC(38,20)", "DECIMAL(38,20)", "NUMBER(38,20)", "NUMBER(38,20)", "BIGNUMERIC(38,20)"),
    ),
    ({"type": "float"}, ("REAL", "REAL", "BINARY_FLOAT", "FLOAT", "FLOAT64")),
    ({"type": "double"}, ("DOUBLE PRECISION", "FLOAT(53)", "BINARY_DOUBLE", "DOUBLE", "FLOAT64")),
    ({"type": "boolean"}, ("BOOLEAN", "BIT", "NUMBER(1)", "BOOLEAN", "BOOL")),
    ({"type": "char", "length": 3}, ("CHAR(3)", "NCHAR(3)", "CHAR(3)", "CHAR(3)", "STRING(3)")),
    (
        {"type": "string", "length": 50},
        ("VARCHAR(50)", "NVARCHAR(50)", "VARCHAR2(50)", "VARCHAR(50)", "STRING(50)"),
    ),
    (
        {"type": "string", "length": 5000},
        ("VARCHAR(5000)", "NVARCHAR(MAX)", "CLOB", "VARCHAR(5000)", "STRING(5000)"),
    ),
    ({"type": "text"}, ("TEXT", "NVARCHAR(MAX)", "CLOB", "VARCHAR", "STRING")),
    (
        {"type": "binary", "length": 16},
        ("BYTEA", "VARBINARY(16)", "RAW(16)", "BINARY(16)", "BYTES(16)"),
    ),
    ({"type": "date"}, ("DATE", "DATE", "DATE", "DATE", "DATE")),
    ({"type": "time"}, ("TIME", "TIME", "INTERVAL DAY(0) TO SECOND(0)", "TIME", "TIME")),
    (
        {"type": "timestamp"},
        ("TIMESTAMP", "DATETIME2", "TIMESTAMP", "TIMESTAMP_NTZ", "DATETIME"),
    ),
    (
        {"type": "timestamptz"},
        ("TIMESTAMPTZ", "DATETIMEOFFSET", "TIMESTAMP WITH TIME ZONE", "TIMESTAMP_TZ", "TIMESTAMP"),
    ),
    ({"type": "uuid"}, ("UUID", "UNIQUEIDENTIFIER", "RAW(16)", "VARCHAR(36)", "STRING")),
    ({"type": "json"}, ("JSONB", "NVARCHAR(MAX)", "CLOB", "VARIANT", "JSON")),
]


@pytest.mark.parametrize("neutral,expected", TYPE_TABLE, ids=lambda v: str(v)[:40])
def test_neutral_types_translate_for_all_five_platforms(neutral, expected):
    assert tuple(translate_type(p, neutral) for p in TARGET_PLATFORMS) == expected


def test_the_type_table_covers_every_neutral_type():
    assert {t["type"] for t, _ in TYPE_TABLE} == set(NEUTRAL_TYPES)


@pytest.mark.parametrize(
    "platform,name,expected",
    [
        ("postgresql", "dim_customer", "dim_customer"),
        ("postgresql", "user", '"user"'),
        ("postgresql", "has space", '"has space"'),
        ("sqlserver", "order", "[order]"),
        ("bigquery", "group", "`group`"),
        ("oracle", 'a"b', '"a""b"'),
    ],
)
def test_identifiers_are_quoted_only_when_unsafe(platform, name, expected):
    assert ident(platform, name) == expected


def test_a_long_index_name_is_shortened_with_a_stable_hash():
    name = index_name("postgresql", "fact_" + "x" * 40, ["customer_key", "product_key"])
    assert len(name) <= 63 and name.startswith("ix_")
    assert name == index_name("postgresql", "fact_" + "x" * 40, ["customer_key", "product_key"])
    assert index_name("postgresql", "fact_sales", ["a", "b"]) == "ix_fact_sales_a_b"


# --- literal escaping -----------------------------------------------------------------


def unknown_row(platform: str, kind: str, default) -> str:
    """The values the dimension's unknown row inserts, with a default for column ``v``."""
    table = DdlTable(
        uuid.UUID(int=9),
        "core",
        "dim_x",
        "dimension",
        [
            DdlColumn("k", {"type": "bigint"}, False, "sk", id=uuid.UUID(int=1)),
            DdlColumn("v", {"type": kind}, False, "attribute", id=uuid.UUID(int=2)),
        ],
        {"surrogate_key": -1, "defaults": {"v": default}},
    )
    text = Warehouse(platform).save([table], SCHEMAS, DATES).text(table.id)
    row = section(text, "Unknown row")
    return row.split("VALUES (" if platform == "sqlserver" else "SELECT ")[1].split("\n")[0]


# default -> the literal expected per platform: postgresql, sqlserver, oracle, snowflake, bigquery
ESCAPES = [
    ("it's", ("'it''s'", "N'it''s'", "'it''s'", "'it''s'", "'it\\'s'")),
    ("x\\", ("'x\\'", "N'x\\'", "'x\\'", "'x\\\\'", "'x\\\\'")),
    (
        "\\'; DROP",
        ("'\\''; DROP'", "N'\\''; DROP'", "'\\''; DROP'", "'\\\\''; DROP'", "'\\\\\\'; DROP'"),
    ),
]


@pytest.mark.parametrize("default,expected", ESCAPES, ids=["quote", "backslash", "both"])
@pytest.mark.parametrize("index,platform", list(enumerate(TARGET_PLATFORMS)))
def test_string_defaults_are_escaped_for_the_dialect(index, platform, default, expected):
    assert f"-1, {expected[index]}" in unknown_row(platform, "string", default)


def test_bigquery_timestamp_defaults_are_datetime_literals():
    row = unknown_row("bigquery", "timestamp", "2000-01-01 00:00:00")
    assert "DATETIME '2000-01-01 00:00:00'" in row and "TIMESTAMP" not in row


@pytest.mark.parametrize("platform", TARGET_PLATFORMS)
def test_boolean_defaults_are_boolean_literals(platform):
    true = "1" if platform in ("sqlserver", "oracle") else "TRUE"
    for default in ("true", 1):
        assert f"-1, {true}" in unknown_row(platform, "boolean", default)


# --- endpoints ------------------------------------------------------------------------


@pytest.fixture
def modelled(roles: RoleClients) -> RoleClients:
    response = roles.client("editor").post(base(roles), json={"target_platform": "postgresql"})
    assert response.status_code == 201, response.text
    customers = dimension(roles, "dim_customer")
    column(
        roles,
        customers["id"],
        name="customer_id",
        data_type={"type": "string", "length": 20},
        role="nk",
    )
    sales = fact(roles)
    column(
        roles,
        sales["id"],
        name="customer_key",
        data_type={"type": "bigint"},
        role="fk",
        references_table_id=customers["id"],
    )
    dimension(roles, "dim_region", layer="mart")
    roles.tables = {"customers": customers, "sales": sales}  # type: ignore[attr-defined]
    return roles


def files_url(roles: RoleClients) -> str:
    return f"{base(roles)}/ddl/files"


def text_of(roles: RoleClients, path: str, role: str = "viewer") -> str:
    response = roles.client(role).get(f"{files_url(roles)}/{path}")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/sql")
    return response.text


def test_a_member_lists_the_files_run_all_first_then_in_run_order(modelled: RoleClients):
    response = modelled.client("viewer").get(files_url(modelled))

    assert response.status_code == 200, response.text
    listing = response.json()
    assert listing["platform"] == "postgresql"
    assert [(f["path"], f["layer"], f["table"], f["step"]) for f in listing["items"]] == [
        ("run-all.sql", None, None, None),
        ("core/dim_customer.sql", "core", "dim_customer", 1),
        ("core/fact_sales.sql", "core", "fact_sales", 2),
        ("mart/dim_region.sql", "mart", "dim_region", 3),
    ]
    sales = text_of(modelled, "core/fact_sales.sql")
    assert listing["items"][2]["line_count"] == len(sales.splitlines())
    assert "CREATE TABLE IF NOT EXISTS core.fact_sales" in sales
    assert "REFERENCES core.dim_customer (dim_customer_key)" in sales
    joined = text_of(modelled, "run-all.sql")
    assert joined.index("core/dim_customer.sql") < joined.index("core/fact_sales.sql")
    assert sales in joined


def test_a_model_change_updates_the_file_in_the_same_save(modelled: RoleClients):
    sales = modelled.tables["sales"]  # type: ignore[attr-defined]
    text_of(modelled, "core/fact_sales.sql")  # the files exist
    added = column(
        modelled,
        sales["id"],
        name="note",
        data_type={"type": "string", "length": 20},
        is_nullable=True,
        role="attribute",
    )

    assert "ADD COLUMN IF NOT EXISTS note VARCHAR(20);" in text_of(modelled, "core/fact_sales.sql")

    renamed = modelled.client("editor").patch(
        f"{base(modelled)}/tables/{sales['id']}/columns/{added['id']}",
        json={"version": added["version"], "name": "remark"},
    )
    assert renamed.status_code == 200, renamed.text
    text = text_of(modelled, "core/fact_sales.sql")
    assert "RENAME COLUMN note TO remark;" in text
    assert "ADD COLUMN IF NOT EXISTS remark VARCHAR(20);" in text


def test_a_deleted_table_loses_its_file(modelled: RoleClients):
    region = next(
        f
        for f in modelled.client("viewer").get(files_url(modelled)).json()["items"]
        if f["table"] == "dim_region"
    )
    tables = modelled.client("viewer").get(f"{base(modelled)}/tables").json()
    [region_table] = [t for t in tables["items"] if t["name"] == "dim_region"]
    deleted = modelled.client("editor").delete(f"{base(modelled)}/tables/{region_table['id']}")
    assert deleted.status_code == 204, deleted.text

    paths = [f["path"] for f in modelled.client("viewer").get(files_url(modelled)).json()["items"]]
    assert region["path"] not in paths
    missing = modelled.client("viewer").get(f"{files_url(modelled)}/{region['path']}")
    assert missing.status_code == 404


def test_the_zip_holds_every_file_in_its_layer_folder(modelled: RoleClients):
    response = modelled.client("viewer").get(f"{base(modelled)}/ddl/zip")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(response.content)).namelist()
    assert sorted(names) == [
        "core/dim_customer.sql",
        "core/fact_sales.sql",
        "mart/dim_region.sql",
        "run-all.sql",
    ]


def test_ddl_before_set_up_is_404(roles: RoleClients):
    assert roles.client("viewer").get(files_url(roles)).status_code == 404
    assert roles.client("viewer").get(f"{base(roles)}/ddl/zip").status_code == 404
    assert roles.client("owner").post(f"{base(roles)}/ddl/reset").status_code == 404


def test_only_owners_reset_and_the_job_rebuilds_the_files(modelled: RoleClients):
    sales = modelled.tables["sales"]  # type: ignore[attr-defined]
    text_of(modelled, "core/fact_sales.sql")
    column(
        modelled,
        sales["id"],
        name="note",
        data_type={"type": "integer"},
        is_nullable=True,
        role="attribute",
    )
    assert "-- Columns" in text_of(modelled, "core/fact_sales.sql")
    assert modelled.client("editor").post(f"{base(modelled)}/ddl/reset").status_code == 403

    response = modelled.client("owner").post(f"{base(modelled)}/ddl/reset")

    assert response.status_code == 202, response.text
    job = modelled.client("owner").get(f"/api/v1/jobs/{response.json()['job_id']}").json()
    assert (job["type"], job["status"]) == (DDL_RESET_JOB, "succeeded")
    text = text_of(modelled, "core/fact_sales.sql")
    assert "-- Columns" not in text and "note INTEGER" in text


def test_one_reset_runs_at_a_time(modelled: RoleClients):
    queue = QueuedJobRunner()
    queue.register(DDL_RESET_JOB, lambda params, ctx: None)
    state = modelled.app.state
    warehouse = modelled.client("viewer").get(base(modelled)).json()
    JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        modelled.workspace_id,
        DDL_RESET_JOB,
        {"data_warehouse_id": warehouse["id"]},
        title="Reset DDL files",
        created_by=modelled.user("owner").id,
    )

    refused = modelled.client("owner").post(f"{base(modelled)}/ddl/reset")

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "ddl_reset_running"


def test_a_savepoint_rollback_keeps_the_earlier_changes_for_the_ddl_files(
    modelled: RoleClients,
):
    sales = modelled.tables["sales"]  # type: ignore[attr-defined]
    text_of(modelled, "core/fact_sales.sql")
    with Session(modelled.app.state.engine) as db, db.begin():
        column = db.scalars(
            sa.select(DwColumnRecord).where(
                DwColumnRecord.table_id == uuid.UUID(sales["id"]),
                DwColumnRecord.name == "customer_key",
            )
        ).one()
        column.name = "client_key"
        db.flush()
        savepoint = db.begin_nested()
        savepoint.rollback()

    with Session(modelled.app.state.engine) as db:
        record = db.get(DdlFileRecord, uuid.UUID(sales["id"]))
        assert record is not None
        assert "RENAME COLUMN customer_key TO client_key" in record.content
