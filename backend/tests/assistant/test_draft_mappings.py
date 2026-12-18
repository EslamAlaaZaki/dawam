"""AI mapping drafts (spec §6.9 "AI generation", story 101): Draft Core mappings and Draft
Mart mappings start a background job per Layer (Redraft mappings: one table); the Assistant's
``draft_core_mappings`` and ``draft_mart_mappings`` start the same job. The drafts land as
suggestions in Mappings > Suggested, which owners and editors accept or reject one by one.
The model is the scripted fake provider; jobs run inline in tests."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.assistant import MAPPING_DRAFT_JOB
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.llm import Reply
from dawam.modules.warehouse import MappingDraftService
from dawam.modules.warehouse.mapping_draft import DraftBranch, DraftColumn, DraftTable
from dawam.modules.warehouse.tables import ColumnMappingRecord
from dawam.modules.workspaces import WorkspaceService
from tests.assistant.test_chat import ask, conversation, tool
from tests.assistant.test_generate_dw import (
    CUSTOMERS,
    ORDERS,
    dw,
    generate_first,
)
from tests.assistant.test_generate_dw import staged as staged  # a fixture
from tests.assistant.test_jobs import model as model
from tests.audit.trail import listed

CUSTOMER = "core.dim_customer"


def customer_draft(name: str = "Shop", **overrides: Any) -> dict[str, Any]:
    branch = {
        "name": name,
        "driving_input": CUSTOMERS,
        "columns": [
            {
                "column": "customer_no",
                "mapping_type": "direct",
                "sql_expression": f"{CUSTOMERS}.customer_no",
                "rule_text": "The shop's customer number.",
            },
            {
                "column": "name",
                "mapping_type": "derived",
                "sql_expression": f"TRIM({CUSTOMERS}.name)",
            },
            {"column": "city", "mapping_type": "direct", "sql_expression": f"{CUSTOMERS}.city"},
        ],
    }
    return {"table": "dim_customer", "branches": [branch | overrides]}


def sales_draft() -> dict[str, Any]:
    return {
        "table": "core.fact_sales",
        "branches": [
            {
                "name": "Shop",
                "driving_input": ORDERS,
                "columns": [
                    {
                        "column": "dim_customer_key",
                        "mapping_type": "lookup",
                        "lookup": {
                            "nk_inputs": [f"{CUSTOMERS}.customer_no"],
                            "as_of_input": f"{ORDERS}.order_date",
                        },
                    },
                    {
                        "column": "order_no",
                        "mapping_type": "direct",
                        "sql_expression": f"{ORDERS}.order_no",
                    },
                    {
                        "column": "amount",
                        "mapping_type": "direct",
                        "sql_expression": f"{ORDERS}.amount",
                    },
                ],
            }
        ],
    }


def two_systems() -> dict[str, Any]:
    """dim_customer fed by two branches, with its table rule."""
    draft = customer_draft()
    draft["branches"].append(customer_draft("Web")["branches"][0])
    draft["integration_rule"] = "One row per customer number; the shop wins."
    draft["match_keys"] = ["customer_no"]
    return draft


def script(fake_llm, *drafts: list[dict[str, Any]]) -> None:
    """A mapping draft job whose model sends each of ``drafts`` in turn."""
    fake_llm.script(
        *(
            Reply(tool_calls=(tool("draft_mappings", f"d{n}", drafts=tables),))
            for n, tables in enumerate(drafts)
        ),
        Reply(text="Drafted."),
    )


def status(roles, layer: str = "core") -> dict[str, Any]:
    response = roles.client("editor").get(f"{dw(roles)}/mapping-drafts/{layer}")
    assert response.status_code == 200, response.text
    return response.json()


def run(roles, fake_llm, *drafts, layer: str = "core", tables=None) -> dict[str, Any]:
    """Press Draft Core mappings (or Redraft mappings of ``tables``); the job runs inline."""
    script(fake_llm, *drafts)
    roles.app.state.services.clock.advance(timedelta(seconds=1))
    body = {"tables": tables} if tables else None
    response = roles.client("editor").post(f"{dw(roles)}/mapping-drafts/{layer}", json=body)
    assert response.status_code == 202, response.text
    return status(roles, layer)["job"]


def suggested(roles, layer: str = "core") -> list[dict[str, Any]]:
    response = roles.client("editor").get(
        f"{dw(roles)}/mapping-suggestions", params={"layer": layer}
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


def accept(roles, suggestion_id: str, status_code: int = 204):
    response = roles.client("editor").post(
        f"{dw(roles)}/mapping-suggestions/{suggestion_id}/accept"
    )
    assert response.status_code == status_code, response.text
    return response


def reject(roles, suggestion_id: str) -> list[str]:
    response = roles.client("editor").post(
        f"{dw(roles)}/mapping-suggestions/{suggestion_id}/reject"
    )
    assert response.status_code == 200, response.text
    return response.json()["removed"]


def accept_all(roles, layer: str = "core") -> None:
    while rows := suggested(roles, layer):
        accept(roles, next(r for r in rows if not r["depends_on"])["id"])


def mapping(roles, table_id: str) -> dict[str, Any]:
    response = roles.client("viewer").get(f"{dw(roles)}/tables/{table_id}/mapping")
    assert response.status_code == 200, response.text
    return response.json()


def columns(roles, table_id: str, branch: str = "Shop") -> dict[str, dict[str, Any]]:
    [found] = [b for b in mapping(roles, table_id)["branches"] if b["name"] == branch]
    return {c["column_name"]: c for c in found["columns"]}


def provenance(roles, mapping_id: str) -> tuple[Any, Any]:
    """A deliberate storage-property check: the provenance the API shows only as a flag."""
    with roles.app.state.engine.connect() as connection:
        return connection.execute(
            sa.text("select generated, edited_fields from column_mappings where id = :id"),
            {"id": mapping_id},
        ).one()


def edited_fields(roles, table: str, **where: str) -> list[str]:
    """A deliberate storage-property check: the fields a hand save marked."""
    [(key, value)] = where.items()
    with roles.app.state.engine.connect() as connection:
        return connection.execute(
            sa.text(f"select edited_fields from {table} where {key} = :value"), {"value": value}
        ).scalar_one()


# -- starting a run ------------------------------------------------------------------------


def test_draft_core_mappings_runs_a_job_whose_drafts_land_as_suggestions(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)

    job = run(staged, fake_llm, [customer_draft(), sales_draft()])

    assert job["status"] == "succeeded", job["error"]
    assert job["title"] == "Draft the Core mappings" and job["suggestions"] == 2
    rows = suggested(staged)
    assert [(r["kind"], r["table_name"], r["branch_name"]) for r in rows] == [
        ("branch", "dim_customer", "Shop"),
        ("branch", "fact_sales", "Shop"),
    ]
    shop = {c["column_name"]: c for c in rows[0]["branch"]["columns"]}
    assert shop["name"]["sql_expression"] == f"TRIM({CUSTOMERS}.name)"
    assert mapping(staged, core[CUSTOMER]["id"])["branches"] == []
    [notice] = [
        n
        for n in staged.client("editor").get("/api/v1/notifications").json()["items"]
        if n["ref_type"] == "mapping_core_suggestions"
    ]
    assert notice["message"].startswith("Core mappings: 2 suggestions.")

    accept_all(staged)

    by_name = columns(staged, core["core.fact_sales"]["id"])
    assert by_name["dim_customer_key"]["lookup"]["dimension_name"] == "dim_customer"
    assert by_name["amount"]["sql_expression"] == f"{ORDERS}.amount"
    assert by_name["amount"]["edited"] is False
    generated, edited = provenance(staged, by_name["amount"]["id"])
    assert generated["sql_expression"] == f"{ORDERS}.amount" and edited == []


def test_the_assistant_starts_the_same_job_and_makes_no_mapping_change(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fake_llm.script(
        Reply(tool_calls=(tool("draft_core_mappings", tables=["dim_customer"]),)),  # the chat
        Reply(tool_calls=(tool("draft_mappings", "d", drafts=[customer_draft()]),)),  # the job
        Reply(text="Drafted."),  # the job's summary
        Reply(text="Drafting started."),  # the chat's answer
    )
    editor = staged.client("editor")

    events = ask(editor, staged, conversation(editor, staged), "Draft the customer mappings")

    [(_, started)] = [e for e in events if e[0] == "tool"]
    assert started["name"] == "draft_core_mappings" and started["status"] == "ok"
    told = [c.messages[-1].content or "" for c in fake_llm.calls if c.kind == "chat"][-1]
    assert '"started"' in told and "Core > Mappings > Suggested" in told
    job = status(staged)["job"]
    assert job["status"] == "succeeded" and job["tables"] == [CUSTOMER]
    assert [r["kind"] for r in suggested(staged)] == ["branch"]


def test_a_run_already_going_is_refused_and_the_assistant_reports_it(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    queue = QueuedJobRunner()
    queue.register(MAPPING_DRAFT_JOB, lambda params, ctx: None)
    state = staged.app.state
    waiting = JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        staged.workspace_id,
        MAPPING_DRAFT_JOB,
        {"layer": "core", "workspace_id": str(staged.workspace_id)},
        title="Draft the Core mappings",
        created_by=staged.user("editor").id,
    )

    response = staged.client("editor").post(f"{dw(staged)}/mapping-drafts/core")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "mapping_draft_running"

    fake_llm.script(Reply(tool_calls=(tool("draft_core_mappings"),)), Reply(text="It runs."))
    editor = staged.client("editor")
    ask(editor, staged, conversation(editor, staged), "Draft the core mappings")
    told = [c.messages[-1].content or "" for c in fake_llm.calls if c.kind == "chat"][-1]
    assert '"already_running"' in told and str(waiting.id) in told


def test_a_layer_without_tables_cannot_be_drafted(staged, model):
    assert status(staged)["blocked"] == "no_tables"
    response = staged.client("editor").post(f"{dw(staged)}/mapping-drafts/core")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "mapping_draft_unavailable"


def test_a_run_needs_the_warehouse_set_up(roles, model):
    assert status(roles)["blocked"] == "not_set_up"
    response = roles.client("editor").post(f"{dw(roles)}/mapping-drafts/core")
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "mapping_draft_unavailable"
    assert error["details"]["reason"] == "not_set_up"


def test_viewers_cannot_draft_or_review(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    viewer = staged.client("viewer")
    assert viewer.post(f"{dw(staged)}/mapping-drafts/core").status_code == 403
    response = viewer.get(f"{dw(staged)}/mapping-suggestions", params={"layer": "core"})
    assert response.status_code == 403


def test_problems_are_reported_to_the_model_and_fixed(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    bad = customer_draft()
    bad["branches"][0]["columns"][1]["sql_expression"] = f"{CUSTOMERS}.no_such_column"

    job = run(staged, fake_llm, [bad], [customer_draft()])

    assert job["status"] == "succeeded", job["error"]
    answers = [m.content or "" for m in fake_llm.calls[-1].messages if m.role == "tool"]
    assert '"skipped"' in answers[0] and "no_such_column" in answers[0]
    assert [r["kind"] for r in suggested(staged)] == ["branch"]


def test_a_branch_lists_its_unmapped_columns_and_a_resend_adds_only_those(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)
    run(staged, fake_llm, [customer_draft()])
    accept_all(staged)
    with Session(staged.app.state.engine) as db, db.begin():  # a column added since
        db.execute(
            sa.delete(ColumnMappingRecord).where(
                ColumnMappingRecord.id
                == uuid.UUID(columns(staged, core["core.dim_customer"]["id"])["city"]["id"])
            )
        )
    state = staged.app.state
    drafts = MappingDraftService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=state.services.clock)
    )

    read = drafts.inputs(staged.user("editor"), staged.workspace_id, ["dim_customer"])

    assert read["targets"][0]["branches"][0]["unmapped"] == ["city"]
    short = customer_draft()
    short["branches"][0]["columns"].pop()
    run(staged, fake_llm, [short])
    answer = [m.content or "" for m in fake_llm.calls[-1].messages if m.role == "tool"][-1]
    assert "leaves city unmapped" in answer and '"skipped"' in answer
    city = customer_draft()
    city["branches"][0]["columns"] = customer_draft()["branches"][0]["columns"][2:]
    run(staged, fake_llm, [city])
    [row] = suggested(staged)
    accept(staged, row["id"])
    by_name = columns(staged, core["core.dim_customer"]["id"])
    assert {n for n, c in by_name.items() if c["mapping_type"] != "unmapped"} >= {
        "customer_no",
        "name",
        "city",
    }


def test_two_columns_copying_one_input_draw_a_note_not_a_problem(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    state = staged.app.state
    drafts = MappingDraftService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=state.services.clock)
    )
    cols = [
        DraftColumn("customer_no", "direct", f"{CUSTOMERS}.customer_no"),
        DraftColumn("name", "direct", f"{CUSTOMERS}.city"),
        DraftColumn("city", "direct", f"{CUSTOMERS}.city"),
    ]

    plan = drafts.plan(
        staged.user("editor"),
        staged.workspace_id,
        [DraftTable("dim_customer", [DraftBranch("Shop", CUSTOMERS, columns=cols)])],
    )

    [note] = plan.notes
    assert note.code == "duplicate_input" and "city copies the same input as name" in note.message


def test_a_branch_filter_reading_an_unqualified_column_goes_back_to_the_model(
    staged, model, fake_llm
):
    generate_first(staged, fake_llm)
    # A subquery's columns name no table: accepting the branch would refuse it.
    bad = customer_draft(
        filters=f"{CUSTOMERS}.customer_no IN (SELECT customer_no FROM {CUSTOMERS})"
    )

    job = run(staged, fake_llm, [bad], [customer_draft()])

    assert job["status"] == "succeeded", job["error"]
    answers = [m.content or "" for m in fake_llm.calls[-1].messages if m.role == "tool"]
    assert '"skipped"' in answers[0] and "as table.column" in answers[0]
    [row] = suggested(staged)
    assert row["kind"] == "branch"
    assert row["branch"]["filters"] == ""


# -- what a rerun suggests -----------------------------------------------------------------


def test_a_rerun_suggests_changes_to_the_ais_mappings_and_conflicts_with_edits(
    staged, model, fake_llm
):
    core = generate_first(staged, fake_llm)
    run(staged, fake_llm, [customer_draft()])
    accept_all(staged)
    by_name = columns(staged, core[CUSTOMER]["id"])
    # A member edits city by hand: the save marks it edited.
    [shop] = mapping(staged, core[CUSTOMER]["id"])["branches"]
    response = staged.client("editor").put(
        f"{dw(staged)}/tables/{core[CUSTOMER]['id']}/mapping/branches/{shop['id']}"
        f"/columns/{by_name['city']['column_id']}",
        json={
            "mapping_type": "derived",
            "sql_expression": f"UPPER({CUSTOMERS}.city)",
            "version": by_name["city"]["version"],
        },
    )
    assert response.status_code == 200, response.text
    assert columns(staged, core[CUSTOMER]["id"])["city"]["edited"] is True

    changed = customer_draft()
    changed["branches"][0]["columns"][1]["sql_expression"] = f"UPPER(TRIM({CUSTOMERS}.name))"
    run(staged, fake_llm, [changed])

    rows = suggested(staged)
    # customer_no is unchanged: nothing; name is the AI's: a change; city was edited: a
    # change marked with what it overwrites.
    assert [(r["kind"], r["column_name"], r["overwrites"]) for r in rows] == [
        ("change", "name", None),
        ("change", "city", "You edited the mapping type and SQL expression after the last run"),
    ]
    assert rows[1]["current"]["sql_expression"] == f"UPPER({CUSTOMERS}.city)"
    assert rows[1]["mapping"]["sql_expression"] == f"{CUSTOMERS}.city"

    accept(staged, rows[1]["id"])  # the member takes the AI's value back

    city = columns(staged, core[CUSTOMER]["id"])["city"]
    assert city["sql_expression"] == f"{CUSTOMERS}.city" and city["edited"] is False


def test_a_suggestion_whose_mapping_changed_since_is_stale(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)
    run(staged, fake_llm, [customer_draft()])
    accept_all(staged)
    changed = customer_draft()
    changed["branches"][0]["columns"][1]["sql_expression"] = f"UPPER({CUSTOMERS}.name)"
    run(staged, fake_llm, [changed])
    [row] = suggested(staged)
    by_name = columns(staged, core[CUSTOMER]["id"])
    [shop] = mapping(staged, core[CUSTOMER]["id"])["branches"]
    response = staged.client("editor").put(
        f"{dw(staged)}/tables/{core[CUSTOMER]['id']}/mapping/branches/{shop['id']}"
        f"/columns/{by_name['name']['column_id']}",
        json={
            "mapping_type": "derived",
            "sql_expression": f"LOWER({CUSTOMERS}.name)",
            "version": by_name["name"]["version"],
        },
    )
    assert response.status_code == 200, response.text

    error = accept(staged, row["id"], 409).json()["error"]

    assert error["code"] == "suggestion_stale"
    assert error["message"] == (
        "The mapping of name changed since. Reject it, or redraft dim_customer."
    )
    [row] = suggested(staged)
    assert row["out_of_date"] == "The mapping of name changed since."


def test_a_table_rule_needs_its_branches_and_a_reject_cascades(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [two_systems()])

    rows = suggested(staged)
    assert [(r["kind"], r["branch_name"]) for r in rows] == [
        ("branch", "Shop"),
        ("branch", "Web"),
        ("rule", None),
    ]
    rule = rows[2]
    assert set(rule["depends_on"]) == {rows[0]["id"], rows[1]["id"]}
    assert rule["rule"] == {
        "integration_rule": "One row per customer number; the shop wins.",
        "match_keys": ["customer_no"],
    }
    error = accept(staged, rule["id"], 409).json()["error"]
    assert error["code"] == "suggestion_blocked"

    assert set(reject(staged, rows[1]["id"])) == {rows[1]["id"], rule["id"]}
    assert [r["branch_name"] for r in suggested(staged)] == ["Shop"]
    rejected = listed(staged, action="reject")
    assert len(rejected) == 2  # the branch and the rule that needed it
    assert {(e["entity_type"], e["via"]) for e in rejected} == {("mapping_suggestion", "ai")}
    assert any(e["object_name"].endswith(" / Web") for e in rejected)


def test_an_accepted_table_rule_applies(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)
    run(staged, fake_llm, [two_systems()])

    accept_all(staged)

    view = mapping(staged, core[CUSTOMER]["id"])
    assert [b["name"] for b in view["branches"]] == ["Shop", "Web"]
    assert view["integration_rule"] == "One row per customer number; the shop wins."
    assert view["match_keys"] == ["customer_no"]


def test_a_hand_save_marks_the_fields_it_changed(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)
    run(staged, fake_llm, [two_systems()])
    accept_all(staged)
    table = core[CUSTOMER]["id"]
    view = mapping(staged, table)
    shop = view["branches"][0]
    editor = staged.client("editor")
    base = f"{dw(staged)}/tables/{table}/mapping"

    # The AI's mappings start unedited.
    assert edited_fields(staged, "table_mappings", dw_table_id=table) == []
    assert edited_fields(staged, "mapping_branches", id=shop["id"]) == []

    response = editor.patch(
        base, json={"version": view["version"], "integration_rule": "The web wins."}
    )
    assert response.status_code == 200, response.text
    response = editor.patch(
        f"{base}/branches/{shop['id']}",
        json={"version": shop["version"], "filters": f"{CUSTOMERS}.customer_no IS NOT NULL"},
    )
    assert response.status_code == 200, response.text
    city = columns(staged, table)["city"]
    response = editor.put(
        f"{base}/branches/{shop['id']}/columns/{city['column_id']}",
        json={
            "mapping_type": "derived",
            "sql_expression": f"UPPER({CUSTOMERS}.city)",
            "version": city["version"],
        },
    )
    assert response.status_code == 200, response.text

    assert edited_fields(staged, "table_mappings", dw_table_id=table) == ["integration_rule"]
    assert edited_fields(staged, "mapping_branches", id=shop["id"]) == ["filters"]
    assert provenance(staged, columns(staged, table)["city"]["id"])[1] == [
        "mapping_type",
        "sql_expression",
    ]


def test_a_rerun_replaces_waiting_rows_and_a_table_run_only_its_own(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [customer_draft(), sales_draft()])
    first = {r["table_name"]: r["id"] for r in suggested(staged)}

    job = run(staged, fake_llm, [customer_draft("Store")], tables=["dim_customer"])

    assert job["title"] == f"Draft the mappings of {CUSTOMER}"
    rows = suggested(staged)
    assert [(r["table_name"], r["branch_name"]) for r in rows] == [
        ("fact_sales", "Shop"),
        ("dim_customer", "Store"),
    ]
    assert rows[0]["id"] == first["fact_sales"]  # the other table's row waits on

    run(staged, fake_llm, [customer_draft()])  # the whole Layer: every waiting row goes

    assert [(r["table_name"], r["branch_name"]) for r in suggested(staged)] == [
        ("dim_customer", "Shop")
    ]


def test_a_table_run_takes_only_tables_of_its_layer(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    response = staged.client("editor").post(
        f"{dw(staged)}/mapping-drafts/mart", json={"tables": ["dim_customer"]}
    )
    assert response.status_code in (409, 422), response.text


def read_inputs(roles, fake_llm, table: str = "dim_customer") -> str:
    """What the model is shown when it reads the inputs of ``table``."""
    fake_llm.script(
        Reply(tool_calls=(tool("draft_mappings", "r0", tables=[table]),)),
        Reply(text="Read."),
    )
    roles.app.state.services.clock.advance(timedelta(seconds=1))
    response = roles.client("editor").post(f"{dw(roles)}/mapping-drafts/core", json=None)
    assert response.status_code == 202, response.text
    answers = [m.content or "" for m in fake_llm.calls[-1].messages if m.role == "tool"]
    return answers[0]


def test_the_model_sees_each_staging_table_s_source_system_and_must_cover_them_all(
    staged, model, fake_llm
):
    generate_first(staged, fake_llm)

    shown = read_inputs(staged, fake_llm)

    assert '"source_system": "shop"' in shown
    assert "each source system" in shown  # a mapped table may still lack a system's branch


def test_the_aggregate_rule_is_part_of_what_the_model_reads(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    shown = read_inputs(staged, fake_llm)

    assert "or inside an aggregate" in shown
