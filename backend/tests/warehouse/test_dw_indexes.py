"""Indexes of Core and Mart tables (spec §6.9 ``DwIndex``): one or more of a table's
columns, in order, named by DAWAM; only on PostgreSQL, SQL Server and Oracle."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from tests.roles import RoleClients
from tests.warehouse.test_core_mart_model import (
    base,
    code_of,
    column,
    dimension,
    fact,
    get_table,
)


def set_up(roles: RoleClients, platform: str = "postgresql") -> RoleClients:
    response = roles.client("editor").post(base(roles), json={"target_platform": platform})
    assert response.status_code == 201, response.text
    return roles


@pytest.fixture
def warehouse(roles: RoleClients) -> RoleClients:
    return set_up(roles)


def sales(roles: RoleClients) -> tuple[dict, dict[str, str]]:
    """A fact with three columns, and each column's id by name."""
    table = fact(roles)
    for name in ("customer_no", "order_no", "region"):
        column(roles, table["id"], name=name, data_type={"type": "integer"}, role="attribute")
    detail = get_table(roles, table["id"])
    return detail, {c["name"]: c["id"] for c in detail["columns"]}


def indexes_of(roles: RoleClients, table_id: str) -> str:
    return f"{base(roles)}/tables/{table_id}/indexes"


def add_index(roles: RoleClients, table_id: str, columns: list[str], role: str = "editor"):
    return roles.client(role).post(indexes_of(roles, table_id), json={"columns": columns})


def test_an_index_is_columns_in_order_named_by_dawam(warehouse):
    table, ids = sales(warehouse)

    response = add_index(warehouse, table["id"], [ids["region"], ids["customer_no"]])

    assert response.status_code == 201, response.text
    index = response.json()
    assert index["name"] == "ix_fact_sales_region_customer_no"
    assert [c["name"] for c in index["columns"]] == ["region", "customer_no"]
    assert index["generated"] is False and index["edited_fields"] == ["columns"]
    [listed] = get_table(warehouse, table["id"])["indexes"]
    assert listed == index
    summaries = warehouse.client("viewer").get(f"{base(warehouse)}/tables").json()["items"]
    assert next(t for t in summaries if t["id"] == table["id"])["index_count"] == 1


def test_reordering_an_index_renames_it_and_a_stale_version_is_refused(warehouse):
    table, ids = sales(warehouse)
    index = add_index(warehouse, table["id"], [ids["region"], ids["customer_no"]]).json()
    path = f"{indexes_of(warehouse, table['id'])}/{index['id']}"

    response = warehouse.client("editor").patch(
        path, json={"version": 1, "columns": [ids["customer_no"], ids["region"]]}
    )

    assert response.status_code == 200, response.text
    assert response.json()["name"] == "ix_fact_sales_customer_no_region"
    assert response.json()["version"] == 2
    stale = warehouse.client("editor").patch(path, json={"version": 1, "columns": [ids["region"]]})
    assert stale.status_code == 409 and code_of(stale) == "version_conflict"


def test_a_renamed_column_renames_the_index(warehouse):
    table, ids = sales(warehouse)
    add_index(warehouse, table["id"], [ids["region"]])
    response = warehouse.client("editor").patch(
        f"{base(warehouse)}/tables/{table['id']}/columns/{ids['region']}",
        json={"version": 1, "name": "area"},
    )
    assert response.status_code == 200, response.text

    [index] = get_table(warehouse, table["id"])["indexes"]

    assert index["name"] == "ix_fact_sales_area"


def test_the_same_columns_in_the_same_order_are_refused(warehouse):
    table, ids = sales(warehouse)
    add_index(warehouse, table["id"], [ids["region"], ids["customer_no"]])

    again = add_index(warehouse, table["id"], [ids["region"], ids["customer_no"]])

    assert again.status_code == 409 and code_of(again) == "index_exists"
    assert again.json()["error"]["message"] == (
        "This table already has an index on these columns, in this order."
    )
    other_order = add_index(warehouse, table["id"], [ids["customer_no"], ids["region"]])
    assert other_order.status_code == 201


def test_an_index_uses_the_tables_own_columns_each_once(warehouse):
    table, ids = sales(warehouse)
    other = fact(warehouse, name="fact_returns")
    foreign = column(
        warehouse, other["id"], name="qty", data_type={"type": "integer"}, role="attribute"
    )

    assert add_index(warehouse, table["id"], [foreign["id"]]).status_code == 422
    assert add_index(warehouse, table["id"], [ids["region"], ids["region"]]).status_code == 422
    assert add_index(warehouse, table["id"], []).status_code == 422


@pytest.mark.parametrize("platform", ["snowflake", "bigquery"])
def test_platforms_without_indexes_refuse_one(roles, platform):
    set_up(roles, platform)
    table, ids = sales(roles)

    response = add_index(roles, table["id"], [ids["region"]])

    assert response.status_code == 409 and code_of(response) == "indexes_unsupported"
    assert "has no indexes" in response.json()["error"]["message"]


def test_deleting_a_column_deletes_every_index_that_uses_it(warehouse):
    table, ids = sales(warehouse)
    add_index(warehouse, table["id"], [ids["region"], ids["customer_no"]])
    add_index(warehouse, table["id"], [ids["order_no"]])

    response = warehouse.client("editor").delete(
        f"{base(warehouse)}/tables/{table['id']}/columns/{ids['customer_no']}"
    )

    assert response.status_code == 204, response.text
    assert [i["name"] for i in get_table(warehouse, table["id"])["indexes"]] == [
        "ix_fact_sales_order_no"
    ]


def test_a_viewer_cannot_add_an_index(warehouse):
    table, ids = sales(warehouse)
    assert add_index(warehouse, table["id"], [ids["region"]], role="viewer").status_code == 403


def test_deleting_a_generated_index_leaves_a_tombstone_and_a_hand_made_one_none(warehouse):
    table, ids = sales(warehouse)
    made = add_index(warehouse, table["id"], [ids["region"]]).json()
    generated = add_index(warehouse, table["id"], [ids["order_no"]]).json()
    with warehouse.app.state.engine.begin() as connection:  # as an accepted suggestion leaves it
        connection.execute(
            sa.text("update dw_indexes set generation_key = 'k1' where id = :id"),
            {"id": generated["id"]},
        )

    for index in (made, generated):
        response = warehouse.client("editor").delete(
            f"{indexes_of(warehouse, table['id'])}/{index['id']}"
        )
        assert response.status_code == 204, response.text

    assert get_table(warehouse, table["id"])["indexes"] == []
    with warehouse.app.state.engine.connect() as connection:
        tombstones = connection.execute(
            sa.text("select object_type, name from tombstones where object_type = 'dw_index'")
        ).all()
    assert [tuple(t) for t in tombstones] == [("dw_index", "core.fact_sales(order_no)")]


def test_dropping_scd2_drops_the_indexes_on_its_history_columns(warehouse):
    dim = dimension(warehouse, scd_type=2)
    detail = get_table(warehouse, dim["id"])
    ids = {c["name"]: c["id"] for c in detail["columns"]}
    flag = next(c["id"] for c in detail["columns"] if c["role"] == "scd_current_flag")
    nk = column(warehouse, dim["id"], name="customer_no", data_type={"type": "integer"}, role="nk")[
        "id"
    ]
    assert add_index(warehouse, dim["id"], [nk, flag]).status_code == 201
    assert add_index(warehouse, dim["id"], [nk]).status_code == 201
    assert ids  # the history columns are there

    response = warehouse.client("editor").patch(
        f"{base(warehouse)}/tables/{dim['id']}",
        json={"version": get_table(warehouse, dim["id"])["version"], "scd_type": 1},
    )

    assert response.status_code == 200, response.text
    # The index on the current flag goes with the flag; it never shrinks into a copy.
    [left] = get_table(warehouse, dim["id"])["indexes"]
    assert [c["name"] for c in left["columns"]] == ["customer_no"]


def test_indexes_are_dormant_on_a_platform_without_them(warehouse):
    table, ids = sales(warehouse)
    add_index(warehouse, table["id"], [ids["region"]])
    with warehouse.app.state.engine.begin() as connection:  # switched since (a Change Set)
        connection.execute(sa.text("update data_warehouses set target_platform = 'snowflake'"))

    assert get_table(warehouse, table["id"])["indexes"] == []
    summaries = warehouse.client("viewer").get(f"{base(warehouse)}/tables").json()["items"]
    assert next(t for t in summaries if t["id"] == table["id"])["index_count"] == 0
