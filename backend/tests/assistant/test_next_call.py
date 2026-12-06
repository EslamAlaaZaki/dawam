"""Every search match carries an ``open`` call that reads it, and a source-only tool given a
Data Warehouse id names the tool that reads it (#666)."""

from __future__ import annotations

from typing import Any

from tests.assistant import test_chat, test_find_columns, test_source_tools
from tests.assistant.test_source_tools import level, payload, system_id, upload, use

model = test_chat.model
lineage_graph = test_find_columns.lineage_graph
graph = test_find_columns.graph
source = test_source_tools.source


def follow(roles: Any, fake_llm: Any, hit: dict) -> dict:
    """Make the call a match's ``open`` names; it must succeed and read that very object."""
    call = dict(hit["open"])
    status, seen = use(roles, fake_llm, call.pop("tool"), **call)
    assert status == "ok", (hit, seen)
    return payload(seen)


def test_dw_and_kpi_matches_open_with_get_object_and_say_what_they_are(
    roles, model, fake_llm, graph
):
    found = payload(use(roles, fake_llm, "search_workspace", query="amount", limit=20)[1])
    assert found["dw"]
    for hit in found["dw"]:
        assert hit["layer"] and hit["open"] == {"tool": "get_object", "id": hit["id"]}
        if hit["kind"] == "column":
            assert hit["table"] and hit["table_id"] and hit["data_type"]
        else:
            assert hit["table_type"]
        assert follow(roles, fake_llm, hit)["id"] == hit["id"]

    kpi = payload(use(roles, fake_llm, "search_workspace", query="revenue", kinds=["kpi"])[1])[
        "kpi"
    ]
    assert kpi and follow(roles, fake_llm, kpi[0])["object"] == "kpi"


def test_source_and_document_matches_open_with_the_tool_that_reads_them(
    roles, model, fake_llm, source
):
    file_id = upload(roles, source, "design.md", "# Customers\nCustomer data lives here.")
    level(roles, "documents")

    found = payload(use(roles, fake_llm, "search_workspace", query="customer", limit=20)[1])

    assert found["source"]
    for hit in found["source"]:
        assert hit["layer"] == "source" and hit["open"] == {"tool": "get_object", "id": hit["id"]}
        assert follow(roles, fake_llm, hit)["id"] == hit["id"]
    emails = payload(use(roles, fake_llm, "search_workspace", query="email", kinds=["source"])[1])
    columns = [h for h in emails["source"] if h["kind"] == "column"]
    assert columns and all(
        c["table_id"] and (c.get("is_protected") or c["data_type"]) for c in columns
    )

    [passage] = [p for p in found["document"] if p["file_id"] == file_id]
    assert passage["open"] == {"tool": "read_file", "file_id": file_id}
    assert "Customer data lives here" in str(follow(roles, fake_llm, passage))


def test_search_workspace_and_find_columns_rows_open_for_source_and_dw(
    roles, model, fake_llm, source
):
    hits = payload(
        use(roles, fake_llm, "search_workspace", system_id=system_id(source), query="cust")[1]
    )["source"]
    assert hits and follow(roles, fake_llm, hits[0])["id"] == hits[0]["id"]

    rows = payload(use(roles, fake_llm, "find_columns", layer="source", name_like="email")[1])
    assert rows["columns"]
    for row in rows["columns"]:
        assert follow(roles, fake_llm, row)["id"] == row["id"]


def test_find_columns_dw_rows_open(roles, model, fake_llm, graph):
    rows = payload(use(roles, fake_llm, "find_columns", layer="core", name_like="amount")[1])

    assert rows["columns"]
    for row in rows["columns"]:
        assert follow(roles, fake_llm, row)["id"] == row["id"]


def test_source_only_tools_given_a_dw_id_name_get_object(roles, model, fake_llm, graph):
    dw_table, dw_column, kpi = graph["core"], graph["amount_c"], graph["kpi"]
    level(roles, "profiles")
    for tool, arguments in [
        ("get_profile", {"system_id": str(graph["system"]), "table_ids": [dw_table]}),
        ("get_profile", {"system_id": dw_table, "table_ids": [dw_table]}),
        ("get_relationships", {"system_id": dw_table}),
        ("get_pii_findings", {"system_id": dw_column}),
        ("get_relationships", {"system_id": kpi}),
    ]:
        status, seen = use(roles, fake_llm, tool, as_role="editor", **arguments)
        assert status == "error" and "get_object" in seen, (tool, arguments, seen)
        assert "not a Source System object" in seen


def test_system_required_names_what_to_do():
    from dawam.modules.assistant.internal.tools import _source_tables
    from dawam.platform.errors import ApiError

    try:
        _source_tables(None, None)  # type: ignore[arg-type]
    except ApiError as exc:
        assert exc.code == "system_required" and "get_object" in exc.message
