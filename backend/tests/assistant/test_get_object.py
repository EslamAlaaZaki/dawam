"""The assistant's ``get_object`` tool (#664): any object by id, its kind found from the id,
several per call, a DW table with every column's mapping type and SQL expression and its full
mapping, pending catalog suggestions and open comment threads.

Uses the lineage suite's Workspace (see ``test_find_columns``): source ``crm.dbo.orders`` is
staged, ``status`` is accepted as PII and hashed in Staging, ``fact_orders`` (Core) maps
``amount`` directly. Source objects come from the extracted sample source (``staged``: with
its Staging Layer generated), since the lineage suite's source has no Snapshot.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from dawam.modules.assistant.internal.tools import MAX_BRANCH_TEXT, _mapping_view
from tests.assistant import test_chat, test_find_columns, test_source_tools
from tests.assistant.test_source_tools import payload, system_id, table_of, use
from tests.lineage.test_lineage import dw
from tests.roles import RoleClients
from tests.warehouse.test_staging_generation import generate

model = test_chat.model
settings = test_chat.settings
lineage_graph = test_find_columns.lineage_graph
graph = test_find_columns.graph
source = test_source_tools.source


@pytest.fixture
def staged(roles: RoleClients, source: str) -> str:
    """The sample source with a Data Warehouse and its Staging Layer generated."""
    response = roles.client("editor").post(dw(roles), json={"target_platform": "postgresql"})
    assert response.status_code == 201, response.text
    assert generate(roles).status_code in (200, 201, 202), "staging generation"
    return source


def get(roles: RoleClients, fake_llm: Any, as_role: str = "viewer", **arguments: Any) -> Any:
    status, seen = use(roles, fake_llm, "get_object", as_role=as_role, **arguments)
    assert status == "ok", seen
    return payload(seen)


def comment(roles: RoleClients, object_type: str, object_id: str, body: str) -> dict:
    response = roles.client("editor").post(
        f"/api/v1/workspaces/{roles.workspace_id}/comments",
        json={"object_type": object_type, "object_id": object_id, "body": body},
    )
    assert response.status_code == 201, response.text
    return response.json()


def suggest(roles: RoleClients, system: str, table_id: str, column_id: str | None) -> None:
    with roles.app.state.engine.begin() as connection:
        connection.exec_driver_sql(
            "insert into catalog_suggestions (id, source_system_id, src_table_id, src_column_id,"
            " field, value, status, created_at) values (%(id)s, %(s)s, %(t)s, %(c)s,"
            " 'description', %(v)s, 'pending', %(now)s)",
            {
                "id": uuid.uuid4(),
                "s": system,
                "t": table_id,
                "c": column_id,
                "v": f"Suggested for {column_id or 'the table'}",
                "now": datetime.now(UTC),
            },
        )


def test_a_staging_table_needs_no_system_id_and_shows_mapping_types_and_sql(
    roles, model, fake_llm, graph
):
    result = get(roles, fake_llm, id=graph["stg"]["id"])

    assert result["object"] == "dw_table" and result["layer"] == "staging"
    assert result["source_table"]["table"] == "orders"
    columns = {c["name"]: c for c in result["columns"]}
    assert columns["status"]["mapping_type"] == "hashed"
    assert ":pii_salt" in columns["status"]["sql_expression"]
    assert columns["status"]["source_column"] == "status" and columns["status"]["is_pii"]
    assert columns["amount"]["mapping_type"] == "direct"
    assert "mapping" not in result  # Staging maps column by column


def test_a_core_table_carries_its_full_mapping_unless_left_out(roles, model, fake_llm, graph):
    result = get(roles, fake_llm, id=graph["core"])

    amount = next(c for c in result["columns"] if c["name"] == "amount_c")
    assert (amount["mapping_type"], amount["role"]) == ("direct", "measure")
    assert amount["sql_expression"] == f"{graph['stg']['name']}.amount"
    assert result["grain"] == "One row per order" and result["fact_type"] == "transactional"
    assert result["mapping"]["source_layer"] == "staging"
    assert isinstance(result["mapping"]["branches"], list)

    lean = get(roles, fake_llm, id=graph["core"], include_mapping=False)
    assert "mapping" not in lean and lean["columns"] == result["columns"]


def test_a_dw_column_comes_with_its_table(roles, model, fake_llm, graph):
    result = get(roles, fake_llm, id=graph["amount_m"])

    assert result["object"] == "dw_column" and result["name"] == "amount_m"
    assert result["sql_expression"] == "fact_orders.amount_c"
    assert result["table"] == {"id": graph["mart"], "name": "mart_orders", "layer": "mart"}


def test_several_ids_of_mixed_kinds_come_back_in_order_each_failure_in_place(
    roles, model, fake_llm, graph, source
):
    customers = table_of(roles, source)
    missing = str(uuid.uuid4())
    ids = [customers["id"], graph["stg_status"], graph["kpi"], missing, graph["core"]]

    found = get(roles, fake_llm, ids=ids)

    assert [r.get("object") for r in found] == [
        "source_table",
        "dw_column",
        "kpi",
        None,
        "dw_table",
    ]
    assert [r["id"] for r in found] == ids
    assert found[3]["error"]["code"] == "not_found"


def test_a_source_object_names_the_staging_object_built_from_it(roles, model, fake_llm, staged):
    customers = table_of(roles, staged)
    cust_no = next(c for c in customers["columns"] if c["name"] == "cust_no")

    table = get(roles, fake_llm, id=customers["id"])
    column = get(roles, fake_llm, id=cust_no["id"])

    assert table["object"] == "source_table" and table["name"] == "customers"
    assert table["staging_table"]["name"].startswith("stg_")
    by_name = {c["name"]: c for c in table["columns"]}
    assert by_name["cust_no"]["staging_column"] == "cust_no"
    assert set(by_name["national_id"]) == {"id", "name", "is_protected", "pii_category", "link"}
    assert column["object"] == "source_column" and column["table"] == "customers"
    assert column["staging_column"]["name"] == table["staging_table"]["name"]
    assert column["staging_column"]["column"] == "cust_no"


def test_pending_suggestions_show_beside_the_current_value_for_reviewers_only(
    roles, model, fake_llm, source
):
    customers = table_of(roles, source)
    cust_no = next(c for c in customers["columns"] if c["name"] == "cust_no")
    before = get(roles, fake_llm, as_role="editor", id=customers["id"])
    assert "pending_suggestions" not in before
    assert all("pending_suggestions" not in c for c in before["columns"])

    suggest(roles, system_id(source), customers["id"], None)
    suggest(roles, system_id(source), customers["id"], cust_no["id"])

    table = get(roles, fake_llm, as_role="editor", id=customers["id"])
    [on_table] = table["pending_suggestions"]
    assert on_table["field"] == "description"
    assert on_table["suggested"] == "Suggested for the table"
    on_column = next(c for c in table["columns"] if c["name"] == "cust_no")
    assert on_column["pending_suggestions"][0]["suggested"] == f"Suggested for {cust_no['id']}"
    column = get(roles, fake_llm, as_role="editor", id=cust_no["id"])
    assert len(column["pending_suggestions"]) == 1
    assert "pending_suggestions" not in get(roles, fake_llm, as_role="viewer", id=customers["id"])


def test_open_threads_show_with_replies_and_resolved_ones_only_as_a_count(
    roles, model, fake_llm, graph
):
    assert "open_threads" not in get(roles, fake_llm, id=graph["core"])

    root = comment(roles, "dw_table", graph["core"], "Is the grain right?")
    reply = roles.client("viewer").post(
        f"/api/v1/workspaces/{roles.workspace_id}/comments",
        json={
            "object_type": "dw_table",
            "object_id": graph["core"],
            "body": "Yes.",
            "parent_id": root["id"],
        },
    )
    assert reply.status_code == 201, reply.text
    done = comment(roles, "dw_table", graph["core"], "Old question")
    resolved = roles.client("editor").post(
        f"/api/v1/workspaces/{roles.workspace_id}/comments/{done['id']}/resolve"
    )
    assert resolved.status_code == 200, resolved.text

    result = get(roles, fake_llm, id=graph["core"])

    [thread] = result["open_threads"]
    assert (thread["author"], thread["text"]) == ("Editor", "Is the grain right?")
    assert thread["at"] and [r["text"] for r in thread["replies"]] == ["Yes."]
    assert result["resolved_threads"] == 1
    assert "Old question" not in str(result)


def test_an_id_or_ids_is_needed(roles, model, fake_llm, graph):
    status, seen = use(roles, fake_llm, "get_object")
    assert status == "error" and "`ids`" in seen

    status, seen = use(roles, fake_llm, "get_object", ids=[str(uuid.uuid4())] * 21)
    assert status == "error" and "ids" in seen


def test_a_long_branch_clause_is_cut_with_a_note():
    branch = SimpleNamespace(
        name="main",
        driving_input="stg_orders",
        joins="x" * (MAX_BRANCH_TEXT + 50),
        filters="",
        group_by=None,
        having=None,
        errors=[],
    )
    mapping = SimpleNamespace(
        source_layer="staging",
        integration_rule=None,
        match_keys=[],
        notes="",
        branches=[branch],
    )

    [view] = _mapping_view(mapping)["branches"]

    assert view["joins"].endswith("[truncated]") and len(view["joins"]) < MAX_BRANCH_TEXT + 50
    assert "note" in view and view["driving_input"] == "stg_orders"


def test_a_given_kind_returns_only_that_kind_and_names_what_the_id_is(
    roles, model, fake_llm, graph
):
    assert get(roles, fake_llm, id=graph["core"], kind="table")["object"] == "dw_table"
    assert get(roles, fake_llm, id=graph["amount_c"], kind="column")["object"] == "dw_column"
    assert get(roles, fake_llm, id=graph["kpi"], kind="kpi")["object"] == "kpi"

    for object_id, kind, actual in [
        (graph["core"], "column", "dw table"),
        (graph["amount_c"], "table", "dw column"),
        (graph["kpi"], "table", "kpi"),
        (graph["core"], "kpi", "dw table"),
        (graph["core"], "routine", "dw table"),
    ]:
        status, seen = use(roles, fake_llm, "get_object", id=object_id, kind=kind)
        assert status == "error" and f"this id is a {actual}" in seen, (kind, seen)


def test_repeated_ids_come_back_one_for_one(roles, model, fake_llm, graph):
    found = get(roles, fake_llm, id=graph["core"], ids=[graph["kpi"], graph["core"]])

    assert [r["id"] for r in found] == [graph["core"], graph["kpi"], graph["core"]]
