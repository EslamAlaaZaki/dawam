"""Indexes in DW generation (spec §6.9 "AI generation"): on PostgreSQL, SQL Server and Oracle
the generator gives each table its indexes. A new table's come with its suggestion; an
existing table gets one ``index`` suggestion per index it lacks, which needs the new columns
it uses. A rerun never suggests removing or changing an index, nor one a user deleted."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from tests.assistant.test_generate_dw import (
    CUSTOMERS,
    accept,
    accept_all,
    customer,
    dw,
    generate_first,
    inputs,
    plan,
    reject,
    run,
    sales,
    suggested,
    tables,
)
from tests.assistant.test_generate_dw import staged as staged  # a fixture
from tests.assistant.test_jobs import model as model  # a fixture


def ix(*columns: str, why: str = "Filtered on.") -> dict[str, Any]:
    return {"columns": list(columns), "why": why}


def add_ix(*columns: str, why: str = "Filtered on.") -> dict[str, Any]:
    """An ``add_index`` on core.dim_customer."""
    return {
        "action": "add_index",
        "target": "core.dim_customer",
        "columns": list(columns),
        "why": why,
    }


SEGMENT = {
    "action": "add_column",
    "target": "core.dim_customer.segment",
    "column": {"data_type": {"type": "string", "length": 20}, "role": "attribute"},
}


def indexes(roles, name: str) -> list[dict[str, Any]]:
    return tables(roles)[name]["indexes"]


def stored(roles, index_id: str) -> tuple[str | None, list[str]]:
    """A deliberate storage-property check: an index's provenance, which the API leaves out."""
    with roles.app.state.engine.connect() as connection:
        row = connection.execute(
            sa.text("select generation_key, edited_fields from dw_indexes where id = :id"),
            {"id": index_id},
        ).one()
    return row[0], row[1]


def test_a_new_tables_indexes_come_with_it_and_are_applied_as_the_generators(
    staged, model, fake_llm
):
    run(
        staged,
        fake_llm,
        [
            customer(indexes=[ix("customer_no", "scd_current_flag", why="Natural key lookups.")]),
            # DAWAM renames the foreign key after the key it points to; the index follows.
            sales(indexes=[ix("customer_key", why="Joins to customers.")]),
        ],
    )
    rows = {r["table_name"]: r for r in suggested(staged)}

    assert rows["dim_customer"]["table"]["indexes"] == [
        {
            "name": "ix_dim_customer_customer_no_scd_current_flag",
            "columns": ["customer_no", "scd_current_flag"],
            "why": "Natural key lookups.",
        }
    ]
    assert [i["name"] for i in rows["fact_sales"]["table"]["indexes"]] == [
        "ix_fact_sales_dim_customer_key"
    ]
    assert not any(r["kind"] == "index" for r in suggested(staged))

    accept_all(staged)

    [index] = indexes(staged, "core.dim_customer")
    assert [c["name"] for c in index["columns"]] == ["customer_no", "scd_current_flag"]
    assert index["generated"] is True and index["edited_fields"] == []
    key, edited = stored(staged, index["id"])
    assert key and edited == []


def test_an_existing_table_gets_one_suggestion_per_index_it_lacks(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    run(staged, fake_llm, [add_ix("city"), add_ix("name", "city", why="KPI")])

    rows = suggested(staged)
    assert [(r["kind"], r["index"]["name"]) for r in rows] == [
        ("index", "ix_dim_customer_city"),
        ("index", "ix_dim_customer_name_city"),
    ]
    assert rows[1]["index"] == {
        "name": "ix_dim_customer_name_city",
        "columns": ["name", "city"],
        "why": "KPI",
    }
    accept(staged, rows[1]["id"])
    [index] = indexes(staged, "core.dim_customer")
    assert index["name"] == "ix_dim_customer_name_city" and index["generated"] is True


def test_an_index_on_a_suggested_column_needs_that_column(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    run(staged, fake_llm, [SEGMENT, add_ix("segment", "city")])

    column, index = suggested(staged)
    assert column["kind"] == "column" and index["kind"] == "index"
    assert index["depends_on"] == [column["id"]]
    assert index["index"]["name"] == "ix_dim_customer_segment_city"
    blocked = accept(staged, index["id"], 409).json()["error"]
    assert blocked["code"] == "suggestion_blocked"
    assert set(reject(staged, column["id"])) == {column["id"], index["id"]}


def test_accepting_the_column_first_lets_its_index_apply(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [SEGMENT, add_ix("segment")])

    accept_all(staged)

    [index] = indexes(staged, "core.dim_customer")
    assert index["name"] == "ix_dim_customer_segment"


def test_an_index_the_table_has_is_never_suggested_and_only_remove_index_removes_one(
    staged, model, fake_llm
):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [add_ix("city")])
    accept_all(staged)

    run(staged, fake_llm, [add_ix("city")])
    assert suggested(staged) == []
    run(staged, fake_llm, [update_dim()])  # left out: no change
    assert [i["name"] for i in indexes(staged, "core.dim_customer")] == ["ix_dim_customer_city"]

    run(
        staged,
        fake_llm,
        [{"action": "remove_index", "target": "core.dim_customer", "columns": ["city"]}],
    )
    [row] = suggested(staged)
    assert row["kind"] == "remove" and row["index"]["columns"] == ["city"]


def test_an_index_the_user_reordered_is_not_suggested_again(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [add_ix("name", "city")])
    accept_all(staged)
    detail = tables(staged)["core.dim_customer"]
    [index] = detail["indexes"]
    ids = [c["id"] for c in index["columns"]]
    response = staged.client("editor").patch(
        f"{dw(staged)}/tables/{detail['id']}/indexes/{index['id']}",
        json={"version": index["version"], "columns": ids[::-1]},
    )
    assert response.status_code == 200, response.text

    run(staged, fake_llm, [add_ix("name", "city")])

    assert suggested(staged) == []


def test_a_generated_index_a_user_deleted_may_be_suggested_again(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [add_ix("city")])
    accept_all(staged)
    detail = tables(staged)["core.dim_customer"]
    response = staged.client("editor").delete(
        f"{dw(staged)}/tables/{detail['id']}/indexes/{detail['indexes'][0]['id']}"
    )
    assert response.status_code == 204, response.text

    run(staged, fake_llm, [add_ix("city"), add_ix("name")])

    # No tombstones: the deleted index comes back with the new one.
    assert sorted(r["index"]["name"] for r in suggested(staged)) == [
        "ix_dim_customer_city",
        "ix_dim_customer_name",
    ]


def update_dim() -> dict[str, Any]:
    return {"action": "update_table", "target": "core.dim_customer", "table": {"scd_type": 2}}


def test_an_index_on_no_column_is_left_out_with_a_note(staged):
    planned = plan(staged, [customer(indexes=[ix("nowhere"), ix("city"), ix("city", "City")])])

    [table] = [i for i in planned.items if i.object_type == "dw_table" and i.operation == "create"]
    assert [i["columns"] for i in table.payload["indexes"]] == [["city"]]
    left = {n.object: n.message for n in planned.notes if n.code == "index_left_out"}
    assert left.keys() == {
        "core.dim_customer index (nowhere)",
        "core.dim_customer index (city, City)",
    }
    assert left["core.dim_customer index (nowhere)"].startswith(
        "nowhere: no column of this table; its columns are dim_customer_key, "
    )
    assert left["core.dim_customer index (city, City)"] == "An index names each column once."


def test_platforms_without_indexes_get_no_index_suggestions(staged):
    with staged.app.state.engine.begin() as connection:
        connection.execute(sa.text("update data_warehouses set target_platform = 'snowflake'"))

    planned = plan(staged, [customer(indexes=[ix("customer_no")])])

    [table] = [i for i in planned.items if i.object_type == "dw_table" and i.operation == "create"]
    assert "indexes" not in table.payload
    assert [n.code for n in planned.notes if n.code == "indexes_unsupported"] == [
        "indexes_unsupported"
    ]
    read = inputs(staged)
    assert all("source_indexes" not in t for t in read["staging"])


def test_the_inputs_carry_existing_indexes_and_the_source_indexes_of_staging_tables(
    staged, model, fake_llm
):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [add_ix("name", "city")])
    accept_all(staged)
    with staged.app.state.engine.begin() as connection:
        source, system = connection.execute(
            sa.text(
                "select t.source_table_id, s.source_system_id from dw_tables t"
                " join src_tables st on st.id = t.source_table_id"
                " join src_db_schemas s on s.id = st.db_schema_id where t.name = :n"
            ),
            {"n": CUSTOMERS},
        ).one()
        snapshot = uuid.uuid4()
        connection.execute(
            sa.text(
                "insert into snapshots (id, source_system_id, origin, taken_at, is_latest,"
                " content_hash, schema_count, table_count, column_count, routine_count)"
                " values (:id, :s, 'import', :at, true, 'h', 1, 1, 1, 0)"
            ),
            {"id": snapshot, "s": system, "at": datetime.now(UTC)},
        )
        connection.execute(
            sa.text(
                "insert into snapshot_indexes (snapshot_id, src_table_id, name, columns,"
                " is_unique) values (:s, :t, 'ux_customer_no', :c, true)"
            ),
            {"s": snapshot, "t": source, "c": ["CUSTOMER_NO"]},
        )

    read = inputs(staged)

    dim = next(t for t in read["existing"] if t["name"] == "dim_customer")
    assert dim["indexes"] == [{"columns": ["name", "city"]}]  # by name, no handles
    staging = next(t for t in read["staging"] if t["name"] == CUSTOMERS)
    assert staging["source_indexes"] == [{"columns": ["customer_no"], "unique": True}]


def test_the_note_asks_for_indexes_only_on_a_platform_with_them(staged, model, fake_llm):
    run(staged, fake_llm, [customer()])
    assert "give each table its `indexes`" in (fake_llm.calls[-2].messages[-1].content or "")
    with staged.app.state.engine.begin() as connection:
        connection.execute(sa.text("update data_warehouses set target_platform = 'bigquery'"))

    run(staged, fake_llm, [customer()])

    assert "`indexes`" not in (fake_llm.calls[-2].messages[-1].content or "")
