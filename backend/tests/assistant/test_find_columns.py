"""The assistant's ``find_columns`` tool (#663): columns by structured filters over the Source
Schemas and the DW model, with each DW column's mapping type and SQL expression.

Uses the lineage suite's Workspace: source ``crm.dbo.orders`` (amount numeric(12,2), status
varchar(8)) is staged; ``status`` is accepted as PII and hashed in Staging; ``fact_orders``
(Core) and ``mart_orders`` (Mart) map ``amount`` directly.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.assistant import test_chat, test_source_tools
from tests.assistant.test_source_tools import (
    NATIONAL_ID,
    level,
    payload,
    system_id,
    table_of,
    use,
)
from tests.lineage import test_lineage
from tests.lineage.test_lineage import accept_pii
from tests.roles import RoleClients
from tests.warehouse.test_pii_hashing import hash_column

model = test_chat.model
settings = test_chat.settings
lineage_graph = test_lineage.graph
source = test_source_tools.source


@pytest.fixture
def graph(lineage_graph: dict, roles: RoleClients) -> dict:
    accept_pii(roles, lineage_graph["src_status"])
    hash_column(roles, lineage_graph["stg_status"])
    return lineage_graph


def find(roles: RoleClients, fake_llm: Any, **filters: Any) -> dict:
    status, seen = use(roles, fake_llm, "find_columns", **filters)
    assert status == "ok", seen
    return payload(seen)


def names(found: dict) -> set[tuple[str, str]]:
    return {(c["table"], c["name"]) for c in found["columns"]}


def test_hashed_staging_columns_come_back_with_their_expression(roles, model, fake_llm, graph):
    found = find(roles, fake_llm, layer="staging", mapping_type="hashed")

    [row] = found["columns"]
    assert (row["table"], row["name"]) == (graph["stg"]["name"], "status")
    assert row["mapping_type"] == "hashed" and row["layer"] == "staging"
    assert row["is_pii"] is True and row["id"] == graph["stg_status"]
    assert ":pii_salt" in row["sql_expression"]
    assert (found["total"], found["truncated"]) == (1, False)


def test_a_mapped_core_column_carries_its_mapping_type_and_sql(roles, model, fake_llm, graph):
    found = find(roles, fake_llm, layer="core", name_like="AMOUNT")

    [row] = found["columns"]
    assert (row["table"], row["name"], row["mapping_type"]) == ("fact_orders", "amount_c", "direct")
    assert row["sql_expression"] == f"{graph['stg']['name']}.amount"
    assert row["role"] == "measure"


def test_each_filter_narrows_alone(roles, model, fake_llm, graph):
    stg = graph["stg"]["name"]
    everything = find(roles, fake_llm, limit=200)
    assert {"staging", "core", "mart"} == {c["layer"] for c in everything["columns"]}

    assert {c["table"] for c in find(roles, fake_llm, layer="mart")["columns"]} == {"mart_orders"}
    assert names(find(roles, fake_llm, table_id=graph["core"])) >= {("fact_orders", "amount_c")}
    assert {c["table"] for c in find(roles, fake_llm, table_name="fact_")["columns"]} == {
        "fact_orders"
    }
    assert names(find(roles, fake_llm, name_like="STATUS")) == {(stg, "status")}
    assert {c["name"] for c in find(roles, fake_llm, role="measure")["columns"]} == {
        "amount_c",
        "amount_m",
    }
    direct = find(roles, fake_llm, mapping_type="direct")["columns"]
    assert direct and all(c["mapping_type"] == "direct" for c in direct)
    by_system = find(roles, fake_llm, system_id=str(graph["system"]))["columns"]
    assert {c["layer"] for c in by_system} == {"staging"}
    varchar = find(roles, fake_llm, data_type="char(", name_like="stat")["columns"]
    assert {(c["table"], c["name"]) for c in varchar} == {(stg, "status")}
    for key in ("is_pii", "nullable", "has_description"):
        yes = find(roles, fake_llm, **{key: True}, limit=200)
        no = find(roles, fake_llm, **{key: False}, limit=200)
        assert yes["total"] + no["total"] == everything["total"], key
    assert find(roles, fake_llm, semantic_type="nothing like this")["columns"] == []
    assert find(roles, fake_llm, classification="master")["columns"] == []


def test_filters_combine_with_and(roles, model, fake_llm, graph):
    found = find(roles, fake_llm, layer="staging", is_pii=True, name_like="stat", role="attribute")
    assert [c["name"] for c in found["columns"]] == ["status"]

    none = find(roles, fake_llm, layer="core", mapping_type="hashed")
    assert none == {"columns": [], "total": 0, "truncated": False}


def test_source_columns_answer_the_source_filters_and_skip_dw_only_ones(
    roles, model, fake_llm, source
):
    sid = system_id(source)
    customers = table_of(roles, source)

    found = find(roles, fake_llm, layer="source", system_id=sid, table_id=customers["id"])

    assert {c["name"] for c in found["columns"]} == {c["name"] for c in customers["columns"]}
    assert {c["layer"] for c in found["columns"]} == {"source"}
    plain = next(c for c in found["columns"] if c["name"] != "national_id")
    assert plain["system"] and plain["data_type"] and "mapping_type" not in plain
    typed = find(roles, fake_llm, layer="source", data_type=plain["data_type"])["columns"]
    assert plain["id"] in {c["id"] for c in typed}
    assert find(roles, fake_llm, layer="source", role="measure")["columns"] == []
    assert find(roles, fake_llm, layer="source", mapping_type="direct")["columns"] == []


def test_a_protected_source_column_shows_its_category_only(roles, model, fake_llm, source):
    level(roles, "samples")

    found = find(roles, fake_llm, layer="source", is_pii=True)

    [row] = [c for c in found["columns"] if c["name"] == "national_id"]
    assert row["is_pii"] is True
    assert row["pii_category"]
    assert {"data_type", "description", "nullable"}.isdisjoint(row)
    assert NATIONAL_ID not in str(found)
    typed = find(roles, fake_llm, layer="source", is_pii=True, data_type="a")
    assert typed["columns"] == []


def test_the_limit_truncates_and_total_counts_everything(roles, model, fake_llm, graph):
    everything = find(roles, fake_llm, limit=200)["total"]

    found = find(roles, fake_llm, limit=2)

    assert len(found["columns"]) == 2
    assert found["total"] == everything
    assert found["truncated"] == {"shown": 2, "total": everything}


@pytest.mark.parametrize(
    "filters",
    [
        {"layer": "gold"},
        {"mapping_type": "unmapped"},
        {"role": "boss"},
        {"classification": "weird"},
        {"limit": 1001},
    ],
)
def test_an_unknown_value_is_a_validation_error(roles, model, fake_llm, graph, filters):
    status, seen = use(roles, fake_llm, "find_columns", **filters)

    assert status == "error"
    assert next(iter(filters)) in seen


def test_a_viewer_may_use_it_and_it_is_always_offered(roles, model, fake_llm, graph):
    status, _ = use(roles, fake_llm, "find_columns", as_role="viewer", layer="mart")
    assert status == "ok"
    assert "find_columns" in test_chat.tool_names(fake_llm)
