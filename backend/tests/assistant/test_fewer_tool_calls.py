"""Fewer, smarter tool calls (#734): cut lists say what was left out, every result tells the
calls left, older results become digests, ``fields`` and ``get_schema`` keep reads small.

The unit tests need no database. The tool tests use the lineage suite's Workspace and the
extracted sample source (see ``test_get_object``).
"""

from __future__ import annotations

import itertools
import json
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from dawam.modules.assistant.internal.agent import (
    DEFAULT_MAX_TOOL_CALLS,
    ToolOutcome,
    calls_left_footer,
    run_agent,
)
from dawam.modules.assistant.internal.context import FALLBACK_WINDOW, fit_json, shorten_result
from dawam.modules.assistant.internal.prompt import SYSTEM_PROMPT
from dawam.modules.assistant.internal.tools import (
    FIND_COLUMNS_MAX,
    MAX_FILE_TEXT_CHARS,
    MAX_RESULT_CHARS,
    _json,
    _read_file,
    _ReadFile,
)
from dawam.modules.llm import Capabilities, FakeAdapter, Gateway, Message, Reply, ToolCall, ToolSpec
from dawam.platform.errors import ApiError
from tests.assistant import test_chat, test_find_columns, test_get_object, test_source_tools
from tests.assistant.test_get_object import get
from tests.assistant.test_source_tools import (
    NATIONAL_ID,
    payload,
    system_id,
    table_of,
    use,
)
from tests.kpis.test_kpis import a_system, created

model = test_chat.model
settings = test_chat.settings
lineage_graph = test_find_columns.lineage_graph
graph = test_find_columns.graph
source = test_source_tools.source
staged = test_get_object.staged

LOOKUP = ToolSpec("lookup", "Find it.", {"type": "object", "properties": {}})


class Tools:
    def __init__(self, text: str = "found") -> None:
        self.text = text

    def specs(self) -> list[ToolSpec]:
        return [LOOKUP]

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        return ToolOutcome(self.text, "ok")


def run(adapter: FakeAdapter, tools: Tools | None = None, window: int | None = None, **opts: Any):
    clock = itertools.count(0.0, 0.5)
    caps = Capabilities(context_window=window) if window else None
    gateway = Gateway(adapter, model="m", sleep=lambda _: None, capabilities=caps)
    return list(
        run_agent(
            gateway,
            tools or Tools(),
            system="SYSTEM",
            history=[Message("user", "Go")],
            timer=lambda: next(clock),
            **opts,
        )
    )


def calls(n: int) -> tuple[ToolCall, ...]:
    return tuple(ToolCall(f"c{i}", "lookup", {"i": i}) for i in range(n))


# -- the limits ----------------------------------------------------------------------------


def test_the_limits_are_the_new_ones():
    assert DEFAULT_MAX_TOOL_CALLS == 100
    assert MAX_RESULT_CHARS == 150_000 and MAX_FILE_TEXT_CHARS == 100_000
    assert FIND_COLUMNS_MAX == 1_000


# -- truncation says what was left out -----------------------------------------------------


def test_a_cut_list_reports_shown_and_total():
    rows = [{"name": f"c{i}", "note": "x" * 200} for i in range(1000)]

    text = _json({"columns": rows})

    cut = json.loads(text)
    assert len(text) <= MAX_RESULT_CHARS
    assert cut["truncated"] == {"shown": len(cut["columns"]), "total": 1000}


def test_a_cut_batch_lists_the_ids_it_left_out():
    batch = [{"id": f"id-{i}", "object": "dw_table", "text": "y" * 20_000} for i in range(20)]

    cut = json.loads(_json(batch))

    shown = [i["id"] for i in cut["items"]]
    assert shown and len(shown) < 20
    assert sorted(shown + cut["omitted_ids"]) == sorted(i["id"] for i in batch)
    assert cut["truncated"] == {"shown": len(shown), "total": 20}


def test_the_window_share_drops_whole_items_not_json():
    rows = [{"id": f"id-{i}", "note": "z" * 100} for i in range(400)]
    text = json.dumps(rows)

    short = shorten_result(text, 4_000)  # 1/6 of the window: 666 tokens, 2,664 characters

    cut = json.loads(short)  # still JSON
    assert len(short) <= 4_000 // 6 * 4
    assert cut["truncated"]["total"] == 400 and "omitted_ids" not in cut
    assert shorten_result("not json " * 2_000, 4_000).count("characters left out") == 1


def test_fit_json_gives_up_on_text_that_is_not_json():
    assert fit_json("plain text", 3) is None


# -- budget awareness ----------------------------------------------------------------------


def test_the_footer_counts_down_and_warns_from_ten():
    assert calls_left_footer(11) == "\n[tool calls left: 11]"
    warned = calls_left_footer(10)
    assert warned.endswith("[tool calls left: 10]") and "generate_file" in warned


def test_every_result_ends_with_the_calls_left_and_the_prompt_states_the_limit():
    adapter = FakeAdapter().script(Reply(tool_calls=calls(2)), Reply(text="done"))

    run(adapter, max_tool_calls=12)

    messages = adapter.calls[1].messages
    assert "allows 12 tool calls" in (messages[0].content or "")
    results = [m.content or "" for m in messages if m.role == "tool"]
    assert [r.splitlines()[-1] for r in results] == [
        "[tool calls left: 11]",
        "[tool calls left: 10]",
    ]
    assert "stop researching" not in results[0].lower()
    assert "Stop researching" in results[1]


def test_the_system_prompt_teaches_batching_and_planning():
    for text in ("ONCE", "get_schema", "information_schema", "write_plan", "[tool calls left"):
        assert text in SYSTEM_PROMPT


# -- context: digests instead of dropping --------------------------------------------------


def test_past_half_the_window_older_results_become_digests_and_the_newest_stays():
    adapter = FakeAdapter().script(
        Reply(tool_calls=calls(1)),
        Reply(tool_calls=calls(1)),
        Reply(tool_calls=calls(1)),
        Reply(text="done"),
    )

    run(adapter, Tools("A" * 1_900), window=3_000)

    results = [m.content or "" for m in adapter.calls[3].messages if m.role == "tool"]
    assert len(results) == 3
    assert "shortened" in results[0] and len(results[0]) < 700
    assert "A" * 50 in results[2] and "shortened" not in results[2]


class BatchTools(Tools):
    """Reads that run together as one parallel batch."""

    def is_read(self, name: str, arguments: dict[str, Any]) -> bool:
        return True


def test_an_unknown_window_counts_as_the_fallback_one():
    assert FALLBACK_WINDOW == 32_000
    cut = shorten_result("x" * 200_000, None)
    assert len(cut) < 200_000 and "left out" in cut
    assert shorten_result("x" * 10_000, None) == "x" * 10_000

    adapter = FakeAdapter().script(*[Reply(tool_calls=calls(1))] * 4, Reply(text="done"))
    run(adapter, Tools("A" * 20_000))  # 5,000 tokens each: four pass half of 32,000

    results = [m.content or "" for m in adapter.calls[4].messages if m.role == "tool"]
    assert "shortened" in results[0] and "shortened" not in results[3]


def test_a_parallel_batch_the_model_has_not_seen_is_never_digested():
    adapter = FakeAdapter().script(Reply(tool_calls=calls(4)), Reply(text="done"))

    run(adapter, BatchTools("A" * 3_800), window=6_000)  # 4 x 950 tokens: past half, within 75%

    results = [m.content or "" for m in adapter.calls[1].messages if m.role == "tool"]
    assert len(results) == 4 and all("A" * 50 in r and "shortened" not in r for r in results)


def test_results_of_earlier_turns_are_never_digested():
    old = [
        (
            Message("tool", "<data>" + "H" * 3_000 + "</data>", tool_call_id=f"h{i}"),
            Message("tool", "short", tool_call_id=f"h{i}"),
        )
        for i in range(2)
    ]
    history = [
        Message("user", "Earlier"),
        Message(
            "assistant", "", tool_calls=(ToolCall("h0", "lookup", {}), ToolCall("h1", "lookup", {}))
        ),
        old[0][0],
        old[1][0],
        Message("assistant", "Done."),
        Message("user", "Go"),
    ]
    adapter = FakeAdapter().script(
        Reply(tool_calls=calls(1)), Reply(tool_calls=calls(1)), Reply(text="ok")
    )
    gateway = Gateway(
        adapter, model="m", sleep=lambda _: None, capabilities=Capabilities(context_window=3_000)
    )

    list(run_agent(gateway, Tools(), system="S", history=history, history_results=old))

    sent = adapter.calls[2].messages
    assert sum("H" * 50 in (m.content or "") for m in sent) == 2


def test_the_calls_left_footer_counts_executed_calls_only():
    adapter = FakeAdapter().script(
        Reply(tool_calls=calls(1)), Reply(tool_calls=calls(1)), Reply(text="x")
    )

    run(adapter, max_tool_calls=3)

    results = [m.content or "" for m in adapter.calls[2].messages if m.role == "tool"]
    assert [r.splitlines()[-1] for r in results] == ["[tool calls left: 2]", "[tool calls left: 1]"]


def test_no_scoped_job_offers_get_schema():
    from dawam.modules.assistant import dw_generation, kpi_suggestions, mapping_drafts

    for lookups in (
        kpi_suggestions.LOOKUPS,
        kpi_suggestions.DW_LOOKUPS,
        dw_generation.LOOKUPS,
        mapping_drafts.LOOKUPS,
    ):
        assert "get_schema" not in lookups


# -- tools ---------------------------------------------------------------------------------


def test_get_object_fields_keep_id_name_and_object_and_list_the_valid_ones(
    roles, model, fake_llm, graph
):
    result = get(roles, fake_llm, id=graph["stg"]["id"], fields=["layer", "nope"])

    assert {"id", "name", "object", "layer"} <= result.keys()
    assert "columns" not in result and "grain" not in result
    assert result["ignored_fields"] == ["nope"] and "columns" in result["valid_fields"]


def test_column_fields_pick_a_tables_column_names(roles, model, fake_llm, graph):
    result = get(
        roles, fake_llm, id=graph["stg"]["id"], fields=["columns"], column_fields=["data_type", "x"]
    )

    assert all(set(c) <= {"id", "name", "data_type"} for c in result["columns"])
    assert any("data_type" in c for c in result["columns"])
    assert result["ignored_column_fields"] == ["x"]


def test_get_object_reads_a_batch_with_fields(roles, model, fake_llm, graph):
    ids = [graph["stg"]["id"], graph["stg_status"]]

    result = get(roles, fake_llm, ids=ids, fields=["layer"])

    assert [r["id"] for r in result] == ids
    assert result[0]["layer"] == "staging" and "columns" not in result[0]


def test_get_object_given_a_source_system_returns_its_overview(roles, model, fake_llm, staged):
    result = get(roles, fake_llm, id=system_id(staged))

    assert result["object"] == "source_system" and result["id"] == system_id(staged)
    assert "customers" in {t["name"] for t in result["tables"]}
    assert all("columns" not in t for t in result["tables"])


def test_get_schema_reads_a_source_system_by_id_and_by_name(roles, model, fake_llm, staged):
    by_id = payload(use(roles, fake_llm, "get_schema", system_id=system_id(staged))[1])
    [group] = by_id["groups"]
    customers = next(t for t in group["tables"] if t["name"] == "customers")
    assert customers["columns"] and {"id", "name", "data_type"} <= customers["columns"][0].keys()
    name = group["system"]["name"]

    by_name = payload(
        use(roles, fake_llm, "get_schema", system_name=name.upper()[:4], column_fields=["comment"])[
            1
        ]
    )

    [named] = by_name["groups"]
    assert named["system"]["id"] == system_id(staged)
    column = next(t for t in named["tables"] if t["name"] == "customers")["columns"][0]
    assert set(column) <= {"id", "name", "comment"}
    assert table_of(roles, staged)["id"] == customers["id"]


def test_get_schema_reads_a_layer_with_chosen_fields(roles, model, fake_llm, graph):
    result = payload(
        use(
            roles,
            fake_llm,
            "get_schema",
            layer="core",
            fields=["columns", "kind", "zzz"],
            column_fields=["role"],
        )[1]
    )

    [group] = result["groups"]
    assert group["layer"] == "core" and group["tables"]
    table = next(t for t in group["tables"] if t["name"] == "fact_orders")
    assert table["columns"] and all(set(c) <= {"id", "name", "role"} for c in table["columns"])
    assert result["ignored_fields"] == ["zzz"]


def test_get_schema_needs_exactly_one_scope(roles, model, fake_llm, graph):
    status, seen = use(roles, fake_llm, "get_schema")
    assert status == "error" and "exactly one" in seen

    status, seen = use(roles, fake_llm, "get_schema", layer="core", system_name="x")
    assert status == "error"


def test_find_columns_fields_can_ask_for_get_object_details(roles, model, fake_llm, graph):
    status, seen = use(
        roles,
        fake_llm,
        "find_columns",
        layer="staging",
        mapping_type="hashed",
        fields=["sql_expression", "source_column", "nope"],
    )

    found = payload(seen)
    [row] = found["columns"]
    assert status == "ok" and ":pii_salt" in row["sql_expression"]
    assert set(row) <= {"id", "name", "sql_expression", "source_column"}
    assert found["ignored_fields"] == ["nope"]


def test_an_empty_result_does_not_call_valid_fields_ignored(roles, model, fake_llm, graph):
    status, seen = use(
        roles, fake_llm, "find_columns", layer="core", mapping_type="constant", fields=["role"]
    )

    found = payload(seen)
    assert status == "ok" and found["columns"] == []
    assert "ignored_fields" not in found and "valid_fields" not in found


def test_an_empty_string_for_an_optional_filter_counts_as_not_given(roles, model, fake_llm, graph):
    status, seen = use(
        roles, fake_llm, "find_columns", layer="staging", mapping_type="hashed", name_like=""
    )

    assert status == "ok" and payload(seen)["columns"]


def test_list_kpis_fields_replace_a_follow_up_read(roles, model, fake_llm):
    created(roles, name="Loan count", definition="How many loans", source_system_id=a_system(roles))

    kpis = payload(use(roles, fake_llm, "list_kpis", fields=["definition", "formula_sql"])[1])[
        "kpis"
    ]

    [kpi] = kpis
    assert set(kpi) <= {"id", "name", "definition", "formula_sql"}
    assert kpi["definition"] == "How many loans"


def test_read_file_on_a_binary_file_points_to_search_documents():
    def refuse(*_: Any) -> None:
        raise ApiError(415, "not_editable", "Only Markdown can be edited.")

    ctx = SimpleNamespace(
        services=SimpleNamespace(files=SimpleNamespace(read_text=refuse)),
        user=None,
        workspace_id=None,
    )

    with pytest.raises(ApiError) as caught:
        _read_file(ctx, _ReadFile(file_id=uuid.uuid4()))

    assert caught.value.code == "not_text" and "search_documents" in caught.value.message


def test_get_schema_is_open_to_a_viewer_and_keeps_protected_columns_to_name_and_category(
    roles, model, fake_llm, source
):
    system = system_id(source)
    everything = payload(
        use(
            roles,
            fake_llm,
            "get_schema",
            system_id=system,
            fields=["columns"],
            column_fields=["description", "comment", "default", "data_type", "pii_category"],
            as_role="viewer",
        )[1]
    )

    [customers] = [t for g in everything["groups"] for t in g["tables"] if t["name"] == "customers"]
    protected = next(c for c in customers["columns"] if c["name"] == "national_id")
    assert {"description", "comment", "default", "data_type"}.isdisjoint(protected)
    assert NATIONAL_ID not in str(everything)
    via_get_object = payload(
        use(roles, fake_llm, "get_object", id=protected["id"], system_id=system)[1]
    )
    assert {"description", "comment", "default", "data_type"}.isdisjoint(via_get_object)


def test_get_schema_does_not_find_another_workspaces_system(roles, model, fake_llm, source):
    stranger = roles.client("non_member")
    other = stranger.post(
        "/api/v1/workspaces", json={"name": "Other", "agent_model_id": model["id"]}
    ).json()
    theirs = stranger.post(
        f"/api/v1/workspaces/{other['id']}/systems", json={"name": "Theirs", "code": "thr"}
    )
    assert theirs.status_code == 201, theirs.text

    status, seen = use(roles, fake_llm, "get_schema", system_id=theirs.json()["id"])

    assert status == "error" and "not found" in seen


def test_get_schema_by_name_skips_other_systems(roles, model, fake_llm, source):
    status, seen = use(roles, fake_llm, "get_schema", system_name="no such system")

    assert status == "error" and "not found" in seen
