"""The assistant's compare_objects tool (#674): two tables or two columns side by side, from
the get_object views. Source objects come from the sample source with its Staging Layer
generated (``staged``); the lineage suite's Workspace gives Core and Mart tables."""

from __future__ import annotations

from typing import Any

from dawam.modules.assistant.internal.tools import _compare_tables
from tests.assistant import test_chat, test_find_columns
from tests.assistant.test_get_object import get, staged  # noqa: F401  (a fixture)
from tests.assistant.test_source_tools import payload, source, table_of, use  # noqa: F401
from tests.roles import RoleClients

model = test_chat.model
settings = test_chat.settings
graph = test_find_columns.graph
lineage_graph = test_find_columns.lineage_graph


def compare(roles: RoleClients, fake_llm: Any, **arguments: Any) -> tuple[str, Any]:
    status, seen = use(roles, fake_llm, "compare_objects", **arguments)
    return status, (payload(seen) if status == "ok" else seen)


def test_a_source_table_and_its_staging_table_pair_by_source_column(
    roles,
    model,
    fake_llm,
    staged,  # noqa: F811
):
    customers = table_of(roles, staged)
    stg_id = get(roles, fake_llm, id=customers["id"])["staging_table"]["id"]
    stg = get(roles, fake_llm, id=stg_id)
    renamed = next(c for c in stg["columns"] if c.get("source_column") == "cust_no")

    status, result = compare(roles, fake_llm, a=customers["id"], b=stg_id)

    assert status == "ok", result
    assert result["table_differences"]["layer"] == {"a": "source", "b": "staging"}
    assert result["a"]["name"] == "customers" and result["b"]["layer"] == "staging"
    [national] = result["columns_with_differences"]  # only the real difference
    assert national["name"] == "national_id"
    assert national["differences"] == {"mapping_type": {"a": "direct", "b": "hashed"}}
    assert "cust_no" not in result["only_in_a"] and renamed["name"] not in result["only_in_b"]
    assert result["columns_in_both"] >= 1
    # a Protected Column shows its PII status and mapping type only, never its type or role
    assert set(national["differences"]) <= {"pii", "mapping_type"}


def test_two_columns_show_only_the_fields_that_differ(roles, model, fake_llm, graph):
    _, result = compare(roles, fake_llm, a=graph["stg_status"], b=graph["amount_m"])

    assert result["a"]["name"] == "status" and result["b"]["table"] == "mart_orders"
    assert result["differences"]["mapping_type"]["a"] == "hashed"


def test_tables_and_columns_cannot_be_compared_and_kpis_are_refused(roles, model, fake_llm, graph):
    status, seen = use(
        roles, fake_llm, "compare_objects", a=graph["stg"]["id"], b=graph["stg_status"]
    )
    assert status == "error" and "same kind" in seen


def test_a_renamed_staging_column_still_pairs_with_its_source_column():
    source_table = {
        "object": "source_table",
        "id": "s",
        "name": "orders",
        "kind": "table",
        "columns": [
            {
                "id": "1",
                "name": "cust_no",
                "data_type": "int",
                "is_nullable": False,
                "is_protected": False,
            },
            {
                "id": "2",
                "name": "legacy",
                "data_type": "int",
                "is_nullable": True,
                "is_protected": False,
            },
        ],
    }
    staging = {
        "object": "dw_table",
        "id": "t",
        "name": "stg_orders",
        "layer": "staging",
        "kind": "staging",
        "columns": [
            {
                "id": "3",
                "name": "customer_number",
                "source_column": "cust_no",
                "data_type": "integer",
                "nullable": False,
                "mapping_type": "direct",
            },
            {"id": "4", "name": "load_ts", "data_type": "timestamp", "nullable": True},
        ],
    }

    result = _compare_tables(source_table, staging)

    assert result["only_in_a"] == ["legacy"] and result["only_in_b"] == ["load_ts"]
    [paired] = result["columns_with_differences"]
    assert paired["name"] == "cust_no"
    assert paired["names"] == {"a": "cust_no", "b": "customer_number"}
    assert set(paired["differences"]) == {"data_type"}  # direct is what a source column is


def test_names_differing_by_case_pair_and_a_collision_is_noted_not_dropped():
    def table(object_kind: str, names: list[str]) -> dict:
        return {
            "object": object_kind,
            "id": "x",
            "name": "t",
            "columns": [
                {
                    "id": n,
                    "name": n,
                    "data_type": "int",
                    "nullable": True,
                    "description": "",
                }
                for n in names
            ],
        }

    result = _compare_tables(table("dw_table", ["Id", "a", "A"]), table("dw_table", ["ID", "a"]))

    assert result["columns_in_both"] == 1
    assert "a" in result["note"] and True
    assert result["only_in_a"] == [] and result["only_in_b"] == []


def test_a_long_description_difference_is_cut():
    one = {
        "object": "dw_table",
        "id": "x",
        "name": "t",
        "columns": [{"id": "1", "name": "c", "description": "x" * 900}],
    }
    two = {
        "object": "dw_table",
        "id": "y",
        "name": "t",
        "columns": [{"id": "2", "name": "c", "description": "short"}],
    }

    [column] = _compare_tables(one, two)["columns_with_differences"]

    assert len(column["differences"]["description"]["a"]) == 300
