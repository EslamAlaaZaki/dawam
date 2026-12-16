"""AI generation of the Core and Mart Layers (spec §6.9, stories 88, 98, 98a): Generate Core
layer and Generate Mart layer start a ``dw_generate`` job, which the
Assistant's ``generate_dw_schema`` starts too; its design lands as suggestions in Model >
Suggested, one row per change, which the member accepts or rejects. Nothing is applied until then.
The model is the scripted fake provider, so handles, possible duplicates, user overrides and abort
paths are deterministic. Jobs run inline in tests: the fake model is asked
for the job's turns in order."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.assistant import DW_GENERATE_JOB
from dawam.modules.assistant.dw_generation import _spec
from dawam.modules.assistant.internal.json_schema import validate
from dawam.modules.assistant.internal.tools import _generated_table, _GenTable
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.llm import LlmError, Reply
from dawam.modules.llm.internal.e2e import adds
from dawam.modules.warehouse import GENERATION_ACTIONS, GenerationService, KpiHint
from dawam.modules.warehouse.generation import (
    GENERATOR,
    DwColumnHandler,
    DwTableHandler,
    GenerationPlan,
    _load,
    _Planner,
)
from dawam.modules.warehouse.score_trigger import ScoreScheduler
from dawam.modules.warehouse.tables import DataWarehouseRecord
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.errors import ApiError
from tests.assistant.test_chat import ask, conversation, tool
from tests.assistant.test_jobs import model as model  # a fixture
from tests.audit.trail import listed
from tests.llm.test_roles_budgets import BASE as LLM
from tests.roles import RoleClients
from tests.warehouse.test_staging_generation import add_system, seed

CUSTOMERS = "stg_shop_sales_customers"
ORDERS = "stg_shop_sales_orders"


def dw(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse"


def set_up(roles: RoleClients) -> RoleClients:
    """A Data Warehouse with two Staging Tables: customers and orders."""
    editor = roles.client("editor")
    assert editor.post(dw(roles), json={"target_platform": "postgresql"}).status_code == 201
    system = add_system(roles, "shop")
    seed(
        roles,
        system,
        "sales",
        {
            "customers": [("customer_no", "varchar"), ("name", "varchar"), ("city", "varchar")],
            "orders": [
                ("order_no", "varchar"),
                ("customer_no", "varchar"),
                ("order_date", "date"),
                ("amount", "numeric"),
            ],
        },
    )
    response = editor.post(f"{dw(roles)}/staging/generate")
    assert response.status_code in (200, 201), response.text
    return roles


@pytest.fixture
def staged(roles: RoleClients) -> RoleClients:
    return set_up(roles)


def generation(roles: RoleClients) -> GenerationService:
    state = roles.app.state
    return GenerationService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=state.services.clock)
    )


def inputs(roles: RoleClients, **kwargs: Any) -> dict[str, Any]:
    return generation(roles).inputs(roles.user("editor"), roles.workspace_id, **kwargs)


def customer(**overrides: Any) -> dict[str, Any]:
    table = {
        "layer": "core",
        "name": "dim_customer",
        "kind": "dimension",
        "scd_type": 2,
        "is_conformed": True,
        "description": "One row per customer version.",
        "columns": [
            {"name": "customer_no", "data_type": {"type": "string", "length": 20}, "role": "nk"},
            {"name": "name", "data_type": {"type": "string", "length": 200}, "role": "attribute"},
            {"name": "city", "data_type": {"type": "string", "length": 100}, "role": "attribute"},
        ],
    }
    return table | overrides


def sales(**overrides: Any) -> dict[str, Any]:
    table = {
        "layer": "core",
        "name": "fact_sales",
        "kind": "fact",
        "grain": "One row per order.",
        "fact_type": "transactional",
        "columns": [
            {
                "name": "customer_key",
                "data_type": {"type": "bigint"},
                "role": "fk",
                "references": "dim_customer",
                "lookup": {
                    "nk_inputs": [f"{CUSTOMERS}.customer_no"],
                    "as_of_input": f"{ORDERS}.order_date",
                },
            },
            {
                "name": "order_date_key",
                "data_type": {"type": "integer"},
                "role": "fk",
                "references": "date",
                "role_name": "order_date",
            },
            {
                "name": "order_no",
                "data_type": {"type": "string", "length": 20},
                "role": "degenerate_dimension",
            },
            {
                "name": "amount",
                "data_type": {"type": "decimal", "precision": 18, "scale": 2},
                "role": "measure",
                "additivity": "additive",
            },
        ],
    }
    return table | overrides


def as_actions(answer: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An answer as actions: a table (it has a ``layer``) is its ``add_table``."""
    return [adds([a])[0] if "layer" in a else a for a in answer]


def script(fake_llm, *answers: list[dict[str, Any]]) -> None:
    """A generation job whose model reads the inputs, then answers each of ``answers`` in
    turn (a later one is a fix round), as actions."""
    fake_llm.script(
        Reply(tool_calls=(tool("generate_dw_schema", "r"),)),
        *(
            Reply(tool_calls=(tool("generate_dw_schema", f"g{n}", actions=as_actions(a)),))
            for n, a in enumerate(answers)
        ),
        Reply(text="Generated the model."),
    )


def status(roles: RoleClients, layer: str = "core") -> dict[str, Any]:
    response = roles.client("editor").get(f"{dw(roles)}/generation/{layer}")
    assert response.status_code == 200, response.text
    return response.json()


def run(
    roles: RoleClients, fake_llm, *answers: list[dict[str, Any]], layer: str = "core"
) -> dict[str, Any]:
    """Press Generate; the job runs inline. Its final state."""
    script(fake_llm, *answers)
    # Each run starts later than the last, so "the Layer's newest run" is this one.
    roles.app.state.services.clock.advance(timedelta(seconds=1))
    response = roles.client("editor").post(f"{dw(roles)}/generation/{layer}")
    assert response.status_code == 202, response.text
    return status(roles, layer)["job"]


def results(fake_llm) -> list[str]:
    """What each ``generate_dw_schema`` call returned to the model, in order."""
    return [
        m.content or ""
        for m in fake_llm.calls[-1].messages
        if m.role == "tool" and m.tool_call_id is not None
    ]


def suggested(roles: RoleClients, layer: str = "core") -> list[dict[str, Any]]:
    response = roles.client("editor").get(f"{dw(roles)}/suggestions", params={"layer": layer})
    assert response.status_code == 200, response.text
    return response.json()["items"]


def accept(roles: RoleClients, suggestion_id: str, status_code: int = 204, role: str = "editor"):
    response = roles.client(role).post(f"{dw(roles)}/suggestions/{suggestion_id}/accept")
    assert response.status_code == status_code, response.text
    return response


def reject(roles: RoleClients, suggestion_id: str) -> list[str]:
    response = roles.client("editor").post(f"{dw(roles)}/suggestions/{suggestion_id}/reject")
    assert response.status_code == 200, response.text
    return response.json()["removed"]


def accept_all(roles: RoleClients, layer: str = "core") -> None:
    """Accept every suggestion, each once what it needs is accepted."""
    while rows := suggested(roles, layer):
        ready = next(r for r in rows if not r["depends_on"])
        accept(roles, ready["id"])


def tables(roles: RoleClients) -> dict[str, dict[str, Any]]:
    response = roles.client("viewer").get(f"{dw(roles)}/tables")
    assert response.status_code == 200, response.text
    out = {}
    for summary in response.json()["items"]:
        if summary["layer"] != "staging":
            detail = roles.client("viewer").get(f"{dw(roles)}/tables/{summary['id']}").json()
            out[f"{summary['layer']}.{summary['name']}"] = detail
    return out


def provenance(roles: RoleClients, table_id: str) -> dict[str, Any]:
    """A deliberate storage-property check: the provenance the API does not show."""
    with roles.app.state.engine.connect() as connection:
        row = connection.execute(
            sa.text(
                "select generation_key, generated, edited_fields from dw_tables where id = :id"
            ),
            {"id": table_id},
        ).one()
    return {"generation_key": row[0], "generated": row[1], "edited_fields": row[2]}


def handles(roles: RoleClients) -> dict[str, str]:
    """The planner's handle of each Core and Mart table and column (``core.t``,
    ``core.t.c``); the model never sees them."""
    with Session(roles.app.state.engine) as db:
        warehouse = db.scalars(
            sa.select(DataWarehouseRecord).where(
                DataWarehouseRecord.workspace_id == roles.workspace_id
            )
        ).one()
        model = _load(db, warehouse)
        out = {f"{t.layer}.{t.name}": model.handle_of[t.id] for t in model.tables}
        for t in model.tables:
            for c in model.columns[t.id]:
                if c.id in model.handle_of:
                    out[f"{t.layer}.{t.name}.{c.name}"] = model.handle_of[c.id]
        return out


def existing(roles: RoleClients, **kwargs: Any) -> list[dict[str, Any]]:
    """The inputs' existing tables with the planner's handles, for planning tests."""
    found = handles(roles)
    out = []
    for t in inputs(roles, **kwargs)["existing"]:
        name = f"{t['layer']}.{t['name']}"
        columns = [{**c, "handle": found[f"{name}.{c['name']}"]} for c in t.get("columns", [])]
        out.append({**t, "handle": found[name], "columns": columns})
    return out


def rename(target: str, new_name: str) -> dict[str, Any]:
    action = "rename_column" if target.count(".") == 2 else "rename_table"
    return {"action": action, "target": target, "new_name": new_name}


def update(target: str, **fields: Any) -> dict[str, Any]:
    if target.count(".") == 2:
        return {"action": "update_column", "target": target, "column": fields}
    return {"action": "update_table", "target": target, "table": fields}


def again(roles: RoleClients, of: str = "dim_customer", **overrides: Any) -> dict[str, Any]:
    """``customer()`` as the planner reads a regeneration: the table and its columns by
    handle."""
    found = handles(roles)
    table = customer(handle=found[f"core.{of}"])
    table["columns"] = [{**c, "handle": found[f"core.{of}.{c['name']}"]} for c in table["columns"]]
    return table | overrides


def generate_first(roles, fake_llm) -> dict[str, dict[str, Any]]:
    job = run(roles, fake_llm, [customer(), sales()])
    assert job["status"] == "succeeded", job["error"]
    accept_all(roles)
    return tables(roles)


# -- starting a run ------------------------------------------------------------------------


def test_generate_core_layer_starts_a_job_whose_design_lands_as_suggestions(
    staged, model, fake_llm
):
    job = run(staged, fake_llm, [customer(), sales()])

    assert job["status"] == "succeeded" and job["suggestions"] == 3
    assert job["title"] == "Generate the Core layer"
    rows = suggested(staged)
    # The date dimension first (there was none), then dimensions, then facts.
    assert [(r["kind"], r["table_name"]) for r in rows] == [
        ("date", "dim_date"),
        ("table", "dim_customer"),
        ("table", "fact_sales"),
    ]
    fact = rows[2]
    assert set(fact["depends_on"]) == {rows[0]["id"], rows[1]["id"]}
    assert {c["name"] for c in rows[1]["table"]["columns"] if c["dawam"]} >= {
        "dim_customer_key",
        "scd_valid_from",
        "dw_created_ts",
    }
    assert "core.dim_customer" not in tables(staged)
    [notice] = [
        n
        for n in staged.client("editor").get("/api/v1/notifications").json()["items"]
        if n["ref_type"] == "dw_core_suggestions"
    ]
    assert notice["message"].startswith("Core layer: 3 suggestions.")


def test_the_assistant_starts_the_same_job_and_makes_no_model_change(staged, model, fake_llm):
    fake_llm.script(
        Reply(tool_calls=(tool("generate_dw_schema"),)),  # the chat
        Reply(tool_calls=(tool("generate_dw_schema", "r"),)),  # the job reads the inputs
        Reply(tool_calls=(tool("generate_dw_schema", "g", actions=adds([customer(), sales()])),)),
        Reply(text="Generated."),  # the job's summary
        Reply(text="Generation started."),  # the chat's answer
    )
    editor = staged.client("editor")

    events = ask(editor, staged, conversation(editor, staged), "Generate the core and mart layers")

    [(_, started)] = [e for e in events if e[0] == "tool"]
    assert started["name"] == "generate_dw_schema" and started["status"] == "ok"
    told = [c.messages[-1].content or "" for c in fake_llm.calls if c.kind == "chat"][-1]
    assert '"started"' in told and "Core > Model > Suggested" in told
    assert "generate the Mart layer" in told  # never chained
    assert status(staged)["job"]["status"] == "succeeded"
    assert status(staged, "mart")["job"] is None
    assert len(suggested(staged)) == 3


def test_a_run_already_going_is_refused_and_the_assistant_reports_it(staged, model, fake_llm):
    queue = QueuedJobRunner()
    queue.register(DW_GENERATE_JOB, lambda params, ctx: None)
    state = staged.app.state
    waiting = JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        staged.workspace_id,
        DW_GENERATE_JOB,
        {"layer": "core", "workspace_id": str(staged.workspace_id)},
        title="Generate the Core layer",
        created_by=staged.user("editor").id,
    )

    response = staged.client("editor").post(f"{dw(staged)}/generation/core")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "dw_generation_running"

    fake_llm.script(Reply(tool_calls=(tool("generate_dw_schema"),)), Reply(text="Already."))
    editor = staged.client("editor")
    events = ask(editor, staged, conversation(editor, staged), "Generate the core layer")
    [(_, shown)] = [e for e in events if e[0] == "tool"]
    assert shown["status"] == "ok"  # reported, not an error
    told = [c.messages[-1].content or "" for c in fake_llm.calls if c.kind == "chat"][-1]
    assert "already_running" in told and str(waiting.id) in told


def test_a_viewer_cannot_generate(staged, model, fake_llm):
    response = staged.client("viewer").post(f"{dw(staged)}/generation/core")

    assert response.status_code == 403
    fake_llm.script(Reply(tool_calls=(tool("generate_dw_schema"),)), Reply(text="ok"))
    viewer = staged.client("viewer")
    events = ask(viewer, staged, conversation(viewer, staged), "Generate")
    assert [e[1]["status"] for e in events if e[0] == "tool"] == ["refused"]
    assert status(staged)["job"] is None


def test_a_run_needs_the_warehouse_set_up(roles, model):
    assert status(roles)["blocked"] == "not_set_up"
    response = roles.client("editor").post(f"{dw(roles)}/generation/core")
    assert response.status_code == 409
    assert response.json()["error"]["details"]["reason"] == "not_set_up"


def test_a_run_needs_an_agent_model(staged):
    assert status(staged)["blocked"] == "no_model"
    response = staged.client("editor").post(f"{dw(staged)}/generation/core")
    assert response.status_code == 409
    assert response.json()["error"]["details"]["reason"] == "no_model"


def test_mart_is_blocked_until_core_has_a_fact(staged, model, fake_llm):
    assert status(staged, "mart")["blocked"] == "no_core_fact"
    response = staged.client("editor").post(f"{dw(staged)}/generation/mart")
    assert response.status_code == 409
    assert response.json()["error"]["details"]["reason"] == "no_core_fact"
    fake_llm.script(
        Reply(tool_calls=(tool("generate_dw_schema", layer="mart"),)), Reply(text="No.")
    )
    editor = staged.client("editor")
    ask(editor, staged, conversation(editor, staged), "Generate the mart layer")
    assert status(staged, "mart")["job"] is None  # the Assistant cannot bypass it

    run(staged, fake_llm, [customer(), sales()])  # suggested, not accepted: still blocked
    assert status(staged, "mart")["blocked"] == "no_core_fact"
    accept_all(staged)
    assert status(staged, "mart")["blocked"] is None


# -- accepting and rejecting --------------------------------------------------------------


def test_accepting_creates_kimball_tables_with_keys_scd2_lookups_and_provenance(
    staged, model, fake_llm
):
    model_tables = generate_first(staged, fake_llm)

    dim, fact, date = (
        model_tables["core.dim_customer"],
        model_tables["core.fact_sales"],
        model_tables["core.dim_date"],
    )
    roles_of = {c["name"]: c["role"] for c in dim["columns"]}
    assert roles_of["dim_customer_key"] == "sk"  # DAWAM's surrogate key
    assert roles_of["customer_no"] == "nk"
    assert {"scd_valid_from", "scd_valid_to", "scd_current_flag", "row_hash"} <= set(roles_of)
    # One fact references it: not conformed, whatever the model said.
    assert dim["scd_type"] == 2 and dim["is_conformed"] is False
    assert fact["grain"] == "One row per order." and fact["fact_type"] == "transactional"
    columns = {c["name"]: c for c in fact["columns"]}
    assert columns["amount"]["additivity"] == "additive"
    # DAWAM names foreign keys after the keys they point to.
    assert columns["dim_customer_key"]["references_table_id"] == dim["id"]
    assert columns["order_date_date_key"]["references_table_id"] == date["id"]
    assert date["kind"] == "generated"

    mapping = staged.client("viewer").get(f"{dw(staged)}/tables/{fact['id']}/mapping").json()
    [lookup] = [c for c in mapping["columns"] if c["column_name"] == "dim_customer_key"]
    assert lookup["mapping_type"] == "lookup"
    assert lookup["lookup"]["nk_inputs"] == [f"{CUSTOMERS}.customer_no"]

    stored = provenance(staged, dim["id"])
    assert stored["generation_key"] and stored["edited_fields"] == []
    assert stored["generated"]["scd_type"] == 2
    assert stored["generated"]["name"] == "dim_customer"


def test_a_suggestion_waits_for_the_one_it_needs(staged, model, fake_llm):
    run(staged, fake_llm, [customer(), sales()])
    date, dim, fact = suggested(staged)

    response = accept(staged, fact["id"], 409)

    error = response.json()["error"]
    assert error["code"] == "suggestion_blocked"
    assert error["message"] == "Accept core.dim_customer, core.dim_date first." or (
        error["message"] == "Accept core.dim_date, core.dim_customer first."
    )
    accept(staged, date["id"])
    assert accept(staged, fact["id"], 409).json()["error"]["message"] == (
        "Accept core.dim_customer first."
    )
    accept(staged, dim["id"])
    accept(staged, fact["id"])
    assert suggested(staged) == []


def test_rejecting_a_suggestion_rejects_those_that_need_it(staged, model, fake_llm):
    run(staged, fake_llm, [customer(), sales()])
    date, dim, fact = suggested(staged)

    removed = reject(staged, dim["id"])

    assert set(removed) == {dim["id"], fact["id"]}
    assert [r["id"] for r in suggested(staged)] == [date["id"]]
    assert "core.dim_customer" not in tables(staged)  # nothing remembered, nothing applied
    rejected = listed(staged, action="reject")
    assert len(rejected) == 2  # one entry per suggestion
    assert {(e["actor_name"], e["via"]) for e in rejected} == {("Editor", "ai")}
    assert "core.dim_customer" in {e["object_name"] for e in rejected}


def test_a_viewer_cannot_accept_or_reject(staged, model, fake_llm):
    run(staged, fake_llm, [customer(), sales()])
    date = suggested(staged)[0]

    accept(staged, date["id"], 403, role="viewer")
    response = staged.client("viewer").post(f"{dw(staged)}/suggestions/{date['id']}/reject")
    assert response.status_code == 403


def test_a_skipped_action_goes_back_to_the_model_which_fixes_it(staged, model, fake_llm):
    bad = sales()
    bad["columns"][0] = {**bad["columns"][0], "references": "core.dim_missing"}

    job = run(staged, fake_llm, [customer(), bad], [sales()])

    assert job["status"] == "succeeded"
    first, second = results(fake_llm)[1:]
    assert '"skipped"' in first and "Fix round 1 of 2" in first
    assert "core.dim_missing" in first and "which is no table" in first
    assert '"skipped"' not in second and "Done" in second
    assert len(suggested(staged)) == 3


def test_a_job_that_fails_after_a_valid_design_keeps_it(staged, model, fake_llm):
    fake_llm.script(
        Reply(tool_calls=(tool("generate_dw_schema", "r"),)),
        Reply(tool_calls=(tool("generate_dw_schema", "g", actions=adds([customer(), sales()])),)),
        LlmError("bad_request", "The model returned nothing."),
    )
    staged.app.state.services.clock.advance(timedelta(seconds=1))
    staged.client("editor").post(f"{dw(staged)}/generation/core")

    assert status(staged)["job"]["status"] == "succeeded"
    assert len(suggested(staged)) == 3


# -- regeneration --------------------------------------------------------------------------


def test_a_rerun_replaces_every_pending_suggestion_of_the_layer(staged, model, fake_llm):
    run(staged, fake_llm, [customer(), sales()])
    before = {r["id"] for r in suggested(staged)}

    run(staged, fake_llm, [customer()])

    after = suggested(staged)
    assert [r["table_name"] for r in after] == ["dim_customer"]
    assert not before & {r["id"] for r in after}


def test_an_ai_rename_through_its_handle_stays_a_rename(staged, model, fake_llm):
    before = generate_first(staged, fake_llm)["core.dim_customer"]
    key = provenance(staged, before["id"])["generation_key"]

    run(staged, fake_llm, [rename("core.dim_customer", "dim_client")])

    [row] = suggested(staged)
    assert row["kind"] == "change" and row["table_id"] == before["id"]
    assert row["changes"] == [
        {"field": "name", "current": "dim_customer", "suggested": "dim_client"}
    ]
    accept(staged, row["id"])
    after = tables(staged)["core.dim_client"]
    assert after["id"] == before["id"]
    assert provenance(staged, after["id"])["generation_key"] == key


def test_a_new_table_named_like_a_rename_target_is_a_problem(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    found = problems(staged, [again(staged, name="dim_client"), customer(name="dim_client")])

    assert has_problem(found, "core.dim_client", "name of another table in this plan")


def test_a_new_table_may_take_the_name_a_rename_frees(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    old = next(t for t in existing(staged) if t["name"] == "fact_sales")
    renamed = {**sales(), "name": "fact_orders", "handle": old["handle"]}
    renamed["columns"] = []  # its columns stay as they are

    planned = plan(staged, [again(staged), renamed, sales()])

    assert any(i.payload.get("name") == "fact_sales" for i in planned.items)
    assert not any(str(i.payload.get("name", "")).endswith("_2") for i in planned.items)


def test_a_renamed_table_may_reference_a_table_created_in_the_same_plan(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    old = next(t for t in existing(staged) if t["name"] == "fact_sales")
    shop = {**sales()["columns"][0], "name": "shopper_key", "references": "dim_shopper"}
    renamed = {**sales(), "name": "fact_orders", "handle": old["handle"], "columns": [shop]}

    planned = plan(staged, [again(staged), customer(name="dim_shopper"), renamed, sales()])

    assert any(i.payload.get("name") == "dim_shopper" for i in planned.items)


def test_a_new_column_may_take_the_name_a_rename_frees(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    table = again(staged)
    city = next(c for c in table["columns"] if c["name"] == "city")
    table["columns"] = [c for c in table["columns"] if c is not city]
    table["columns"] += [{**city, "name": "town"}, {**column_of("city"), "handle": None}]

    planned = plan(staged, [table])

    assert not any(str(i.payload.get("name", "")).endswith("_2") for i in planned.items)
    assert any(
        c.get("name") == "city"
        for i in planned.items
        for c in [i.payload, *i.payload.get("columns", [])]
        if isinstance(c, dict)
    ), [i.payload for i in planned.items]


def test_two_new_columns_with_one_name_are_a_problem(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    twin = {"name": "region", "data_type": {"type": "string", "length": 50}, "role": "attribute"}
    table = again(staged)
    table["columns"] = [*table["columns"], twin, twin]

    found = problems(staged, [table])

    assert has_problem(found, "core.dim_customer.region", "Two new columns are named region")


def test_a_change_to_a_field_the_user_edited_is_one_row_with_a_warning(staged, model, fake_llm):
    dim = generate_first(staged, fake_llm)["core.dim_customer"]
    response = staged.client("editor").patch(
        f"{dw(staged)}/tables/{dim['id']}",
        json={"version": dim["version"], "description": "Customers, as the business sees them."},
    )
    assert response.status_code == 200, response.text
    assert provenance(staged, dim["id"])["edited_fields"] == ["description"]
    assert tables(staged)["core.dim_customer"]["edited_fields"] == ["description"]

    # The AI changes its mind: the override and another field are one row, with a warning.
    run(staged, fake_llm, [update("core.dim_customer", description="A buyer.", scd_type=1)])
    [row] = suggested(staged)
    assert row["kind"] == "change" and row["out_of_date"] is None
    assert sorted(c["field"] for c in row["changes"]) == ["description", "scd_type"]
    assert row["overwrites"] == "You edited the description after the last run"

    accept(staged, row["id"])  # it overwrites
    assert tables(staged)["core.dim_customer"]["description"] == "A buyer."


def test_an_update_that_blanks_a_description_suggests_nothing(staged, model, fake_llm):
    described = customer()
    described["columns"] = [
        {**c, "description": "As the customer gave it.", "semantic_type": "city"}
        if c["name"] == "city"
        else c
        for c in described["columns"]
    ]
    job = run(staged, fake_llm, [described, sales()])
    assert job["status"] == "succeeded", job["error"]
    accept_all(staged)

    # The model sees what it would otherwise have to repeat blind.
    existing = next(t for t in inputs(staged)["existing"] if t["name"] == "dim_customer")
    city = next(c for c in existing["columns"] if c["name"] == "city")
    assert city["description"] == "As the customer gave it."
    assert city["semantic_type"] == "city"

    # An update that leaves a description blank never blanks it.
    run(staged, fake_llm, [update("core.dim_customer", description="")])
    assert suggested(staged) == []
    columns = {c["name"]: c for c in tables(staged)["core.dim_customer"]["columns"]}
    assert columns["city"]["description"] == "As the customer gave it."
    assert tables(staged)["core.dim_customer"]["description"] == "One row per customer version."


def test_an_accepted_conflict_takes_the_ai_value_and_ends_the_override(staged, model, fake_llm):
    dim = generate_first(staged, fake_llm)["core.dim_customer"]
    staged.client("editor").patch(
        f"{dw(staged)}/tables/{dim['id']}", json={"version": dim["version"], "description": "Mine"}
    )

    run(staged, fake_llm, [update("core.dim_customer", description="A buyer.")])
    [conflict] = suggested(staged)
    assert conflict["kind"] == "change" and conflict["overwrites"]
    accept(staged, conflict["id"])

    assert tables(staged)["core.dim_customer"]["description"] == "A buyer."
    stored = provenance(staged, dim["id"])
    assert stored["edited_fields"] == [] and stored["generated"]["description"] == "A buyer."


def test_a_suggestion_whose_field_changed_since_is_stale(staged, model, fake_llm):
    dim = generate_first(staged, fake_llm)["core.dim_customer"]
    run(staged, fake_llm, [update("core.dim_customer", description="A buyer.")])
    staged.client("editor").patch(
        f"{dw(staged)}/tables/{dim['id']}", json={"version": dim["version"], "description": "Mine"}
    )

    [row] = suggested(staged)
    assert row["out_of_date"] == "You changed this table after the run."
    assert accept(staged, row["id"], 409).json()["error"]["code"] == "suggestion_stale"


@pytest.mark.parametrize("handle", [None, "tgarbled"])
def test_a_table_sent_without_a_handle_is_the_one_of_that_name(staged, model, fake_llm, handle):
    generate_first(staged, fake_llm)

    planned = plan(staged, [customer(handle=handle, description="A buyer.")])

    assert not any(i.operation == "create" and i.object_type == "dw_table" for i in planned.items)
    assert not any(str(i.payload.get("name", "")).endswith("_2") for i in planned.items)
    assert any(i.label == "core.dim_customer" for i in planned.items if i.operation == "update")


def test_a_table_named_like_one_another_entry_holds_by_handle_is_a_problem(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    found = problems(staged, [again(staged), customer(handle=None)])

    assert has_problem(found, "core.dim_customer", "name of another table in this plan")


def test_a_column_sent_without_a_handle_is_the_column_of_that_name(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    dim = next(t for t in existing(staged) if t["name"] == "dim_customer")

    planned = plan(staged, [customer(handle=dim["handle"])])

    assert not any(i.operation == "create" and i.object_type == "dw_column" for i in planned.items)
    assert not any(str(i.payload.get("name", "")).endswith("_2") for i in planned.items)


def test_a_column_named_like_one_already_matched_by_handle_is_a_problem(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    table = again(staged)
    city = next(c for c in table["columns"] if c["name"] == "city")
    table["columns"].append({**city, "handle": None})

    found = problems(staged, [table])

    assert has_problem(found, "core.dim_customer.city", "Column city exists on dim_customer")


def test_kpis_no_fact_measures_come_back_as_notes_not_problems(staged, model, fake_llm):
    kpi = KpiHint("Complaint resolution time", "days to resolve a complaint")

    noted = generation(staged).plan(
        staged.user("editor"),
        staged.workspace_id,
        [_generated_table(_GenTable.model_validate(t)) for t in [customer(), sales()]],
        layer="core",
        kpis=[kpi, KpiHint("Order sales", "order sales")],
    )

    codes = [(n.code, n.object) for n in noted.notes]
    assert ("kpi_not_covered", "Complaint resolution time") in codes
    assert ("kpi_not_covered", "Order sales") not in codes


def test_a_new_column_of_an_existing_table_is_one_suggestion(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    segment = {"data_type": {"type": "string", "length": 20}, "role": "attribute"}

    run(
        staged,
        fake_llm,
        [{"action": "add_column", "target": "core.dim_customer.segment", "column": segment}],
    )

    [row] = suggested(staged)
    assert row["kind"] == "column" and row["column_name"] == "segment"
    accept(staged, row["id"])
    assert "segment" in {c["name"] for c in tables(staged)["core.dim_customer"]["columns"]}


def test_a_bare_action_gets_an_example_and_its_complete_version_is_kept(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    segment = {"data_type": {"type": "string", "length": 20}, "role": "attribute"}
    bare = {"action": "add_column", "target": "core.dim_customer.segment", "why": "a segment"}

    job = run(
        staged,
        fake_llm,
        [bare],
        [{"action": "add_column", "target": "core.dim_customer.segment", "column": segment}],
    )

    assert job["status"] == "succeeded"
    first, second = results(fake_llm)[1:]
    assert "add_column gives `column`" in first
    assert '"example"' in first and '"role": "degenerate_dimension"' in first
    assert '"skipped"' not in second
    [row] = suggested(staged)
    assert row["column_name"] == "segment"


def test_the_tool_schema_requires_each_actions_details():
    schema = _spec().parameters
    items = schema["properties"]["actions"]["anyOf"][0]["items"]
    defs = schema["$defs"]

    def variant(name: str) -> dict[str, Any]:
        for ref in items["anyOf"]:
            node = defs[ref["$ref"].rsplit("/", 1)[1]]
            if name in node["properties"]["action"]["enum"]:
                return node
        raise AssertionError(name)

    def resolve(node: dict[str, Any]) -> dict[str, Any]:
        return defs[node["$ref"].rsplit("/", 1)[1]] if "$ref" in node else node

    needs = {
        "add_table": "table",
        "update_table": "table",
        "add_column": "column",
        "update_column": "column",
        "rename_table": "new_name",
        "rename_column": "new_name",
        "remove_table": "reason",
        "remove_column": "reason",
        "add_index": "columns",
        "remove_index": "columns",
    }
    assert set(needs) == set(GENERATION_ACTIONS)
    for action, field in needs.items():
        assert {"action", "target", field} <= set(variant(action)["required"]), action
    assert {"data_type", "role"} <= set(
        resolve(variant("add_column")["properties"]["column"])["required"]
    )
    assert resolve(variant("update_column")["properties"]["column"])["minProperties"] == 1
    assert resolve(variant("update_table")["properties"]["table"])["minProperties"] == 1
    table = resolve(variant("add_table")["properties"]["table"])
    assert {"kind", "columns"} <= set(table["required"])
    column = resolve(table["properties"]["columns"]["items"])
    assert {"name", "data_type", "role"} <= set(column["required"])
    assert "why" not in variant("add_column")["required"]
    assert "discriminator" not in str(schema)


def test_a_generated_table_a_user_deleted_may_be_suggested_again(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    for name in ("core.fact_sales", "core.dim_customer"):
        response = staged.client("owner").delete(f"{dw(staged)}/tables/{model_tables[name]['id']}")
        assert response.status_code == 204, response.text
        # A deleted table holds its name until it is purged.
        purged = staged.client("owner").delete(
            f"/api/v1/workspaces/{staged.workspace_id}/deleted/tables/{model_tables[name]['id']}"
        )
        assert purged.status_code == 204, purged.text

    run(staged, fake_llm, [customer()])

    # Nothing remembers the delete: the member rejects the suggestion if it is still unwanted.
    assert [(r["kind"], r["table_name"]) for r in suggested(staged)] == [("table", "dim_customer")]
    assert "deleted_by_users" not in inputs(staged)


# -- the Mart Layer --------------------------------------------------------------------------


def test_mart_reads_accepted_core_only_and_suggests_mart_only(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [again(staged), as_is(staged, "fact_sales"), customer(name="dim_buyer")])
    assert [r["table_name"] for r in suggested(staged)] == ["dim_buyer"]  # pending Core

    job = run(staged, fake_llm, [mart_sales()], layer="mart")

    assert job["status"] == "succeeded", job["error"]
    seen = fake_llm.calls[-2].messages[-1].content or ""  # what the read returned
    assert "dim_buyer" not in seen and "dim_customer" in seen
    [row] = suggested(staged, "mart")
    assert row["kind"] == "table" and row["object_layer"] == "mart"
    assert len(suggested(staged)) == 1  # the Core suggestion is untouched
    accept(staged, row["id"])
    # Now two tables reference the Core dimension: recomputed as conformed after the accept.
    assert tables(staged)["core.dim_customer"]["is_conformed"] is True


@pytest.mark.parametrize(
    ("is_aggregate", "fact_type", "expected_type"),
    [
        (True, None, "periodic_snapshot"),
        (False, None, "transactional"),
        (True, "factless", "factless"),
    ],
)
def test_a_mart_fact_without_grain_is_suggested_and_applies(
    staged, model, fake_llm, is_aggregate, fact_type, expected_type
):
    generate_first(staged, fake_llm)
    fact = mart_sales(grain=None, fact_type=fact_type, is_aggregate=is_aggregate)
    fact["columns"][1]["additivity"] = None

    job = run(staged, fake_llm, [fact], layer="mart")

    assert job["status"] == "succeeded" and job["outcome"] == "1 suggestion."
    [row] = suggested(staged, "mart")
    flags = {flag["code"]: flag["message"] for flag in row["review_flags"]}
    assert "`table.grain`" in flags["missing_grain"]
    assert "total:" in flags["missing_additivity"]
    assert "missing_description" in flags
    if fact_type is None:
        assert f"used `{expected_type}`" in flags["default_fact_type"]
    else:
        assert "default_fact_type" not in flags
    assert row["table"]["fact_type"] == expected_type
    accept(staged, row["id"])
    accepted = tables(staged)["mart.fact_daily_sales"]
    assert accepted["grain"] is None and accepted["fact_type"] == expected_type


def test_a_layer_run_describes_that_layer_only(staged):
    with pytest.raises(ApiError) as caught:
        plan(staged, [customer(), sales(), mart_sales()], layer="core")
    assert caught.value.code == "invalid_generation"
    assert "fact_daily_sales" in str(caught.value.details["problems"])


def test_core_inputs_leave_out_the_mart_layer(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [mart_sales()], layer="mart")
    accept_all(staged, "mart")

    core = {t["name"] for t in inputs(staged, layer="core")["existing"]}
    mart = {t["name"] for t in inputs(staged, layer="mart")["existing"]}
    assert "fact_daily_sales" not in core and "fact_daily_sales" in mart
    assert "dim_customer" in mart  # Mart reads Core


# -- abort paths ---------------------------------------------------------------------------


def test_a_provider_failure_before_a_design_is_collected_leaves_no_suggestion(
    staged, model, fake_llm
):
    fake_llm.script(
        Reply(tool_calls=(tool("generate_dw_schema", "r"),)),
        LlmError("auth", "The provider refused the API key."),
    )

    staged.client("editor").post(f"{dw(staged)}/generation/core")

    job = status(staged)["job"]
    assert job["status"] == "failed"
    assert suggested(staged) == []


def test_a_spent_budget_aborts_generation_with_no_suggestion(staged, model, fake_llm, admin_client):
    budget = admin_client.put(
        f"{LLM}/budgets/workspaces/{staged.workspace_id}", json={"monthly_token_budget": 0}
    )
    assert budget.status_code in (200, 204), budget.text

    staged.client("editor").post(f"{dw(staged)}/generation/core")

    job = status(staged)["job"]
    assert job["status"] == "failed" and "budget" in (job["error"] or "")
    assert suggested(staged) == []


# -- a plan that is collected always applies (#617) ---------------------------------------


def plan(roles: RoleClients, model_tables: list[dict[str, Any]], **kwargs: Any) -> GenerationPlan:
    """Planning as the job does it."""
    return generation(roles).plan(
        roles.user("editor"),
        roles.workspace_id,
        [_generated_table(_GenTable.model_validate(t)) for t in model_tables],
        **kwargs,
    )


def problems(roles: RoleClients, model_tables: list[dict[str, Any]]) -> list[str]:
    with pytest.raises(ApiError) as caught:
        plan(roles, model_tables)
    assert caught.value.code == "invalid_generation"
    return caught.value.details["problems"]


def apply_plan(roles: RoleClients, planned: GenerationPlan) -> None:
    """Apply every planned item for real, in order, through the handlers an accepted
    suggestion goes through, as the generator."""
    handlers = {"dw_table": DwTableHandler(), "dw_column": DwColumnHandler()}
    at = datetime.now(UTC)
    with Session(roles.app.state.engine) as db, db.begin():
        for item in planned.items:
            handler = handlers[item.object_type]
            handler.validate(db, roles.workspace_id, item.operation, item.object_id, item.payload)
            handler.apply(
                db,
                roles.workspace_id,
                item.operation,
                item.object_id,
                item.payload,
                at=at,
                scope=GENERATOR,
            )


def column_of(name: str, role: str = "attribute", **extra: Any) -> dict[str, Any]:
    return {"name": name, "data_type": {"type": "string", "length": 20}, "role": role} | extra


# -- a foreign key takes its key's type ------------------------------------------------------


def fk_types(roles: RoleClients, table: str) -> dict[str, str]:
    return {
        c["name"]: c["data_type"]["type"]
        for c in tables(roles)[table]["columns"]
        if c["role"] == "fk"
    }


def test_a_core_foreign_key_takes_its_keys_type_whatever_the_model_wrote(staged, model, fake_llm):
    wrong = sales()
    for column in wrong["columns"]:
        if column["name"] == "customer_key":
            column["data_type"] = {"type": "integer"}  # the dimension's key is a bigint
        if column["name"] == "order_date_key":
            column["data_type"] = {"type": "bigint"}  # the date key is an integer
    job = run(staged, fake_llm, [customer(), wrong])
    assert job["status"] == "succeeded", job["error"]
    accept_all(staged)

    # DAWAM names them too: after the key they point at.
    assert fk_types(staged, "core.fact_sales") == {
        "dim_customer_key": "bigint",
        "order_date_date_key": "integer",
    }


def test_a_rerun_suggests_the_keys_type_for_a_mismatched_core_foreign_key(staged, model, fake_llm):
    fact = generate_first(staged, fake_llm)["core.fact_sales"]
    # A foreign key typed before the rule (an older run): integer to a bigint key.
    with staged.app.state.engine.begin() as connection:
        connection.execute(
            sa.text(
                'update dw_columns set data_type = \'{"type": "integer"}\' '
                "where table_id = :t and name = 'dim_customer_key'"
            ),
            {"t": fact["id"]},
        )

    change = {"action": "update_column", "target": "core.fact_sales.dim_customer_key"}
    run(staged, fake_llm, [{**change, "column": {"description": "The buyer."}}])

    [row] = [r for r in suggested(staged) if r["kind"] == "change"]
    assert row["column_name"] == "dim_customer_key"
    assert {c["field"] for c in row["changes"]} == {"data_type", "description"}
    accept(staged, row["id"])
    assert fk_types(staged, "core.fact_sales")["dim_customer_key"] == "bigint"


def test_a_mart_foreign_key_takes_the_core_keys_type(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    wrong = mart_sales()
    wrong["columns"][0]["data_type"] = {"type": "integer"}

    job = run(staged, fake_llm, [wrong], layer="mart")
    assert job["status"] == "succeeded", job["error"]
    accept_all(staged, "mart")

    assert fk_types(staged, "mart.fact_daily_sales") == {"dim_customer_key": "bigint"}


def mart_sales(**overrides: Any) -> dict[str, Any]:
    table = {
        "layer": "mart",
        "name": "fact_daily_sales",
        "kind": "fact",
        "grain": "One row per customer per day.",
        "fact_type": "periodic_snapshot",
        "is_aggregate": True,
        "columns": [
            {
                "name": "customer_key",
                "data_type": {"type": "bigint"},
                "role": "fk",
                "references": "core.dim_customer",
            },
            {
                "name": "total",
                "data_type": {"type": "decimal", "precision": 18, "scale": 2},
                "role": "measure",
                "additivity": "additive",
            },
        ],
    }
    return table | overrides


def with_columns(table: dict[str, Any], *columns: dict[str, Any]) -> dict[str, Any]:
    return table | {"columns": [*table["columns"], *columns]}


def has_problem(found: list[str], where: str, message: str) -> bool:
    return any(p.startswith(f"{where}: ") and message in p for p in found)


@pytest.mark.parametrize(
    ("table", "where", "message"),
    [
        (  # 1: a measure on a dimension
            with_columns(customer(), column_of("budget", "measure", additivity="additive")),
            "core.dim_customer.budget",
            "Only a fact has a measure column.",
        ),
        (  # 3: a degenerate dimension on a dimension
            with_columns(customer(), column_of("ticket_no", "degenerate_dimension")),
            "core.dim_customer.ticket_no",
            "Only a fact has a degenerate dimension column.",
        ),
        (  # 4: an additivity on a non-measure
            with_columns(customer(), column_of("segment", additivity="additive")),
            "core.dim_customer.segment",
            "Only a measure has an additivity. (the column's `additivity`)",
        ),
        (  # 5: an SCD type override off a dimension's attribute
            with_columns(sales(), column_of("channel", scd_type_override=2)),
            "core.fact_sales.channel",
            "Only a dimension's attributes have an SCD type override.",
        ),
        (  # 6: a role name on a non-FK
            with_columns(customer(), column_of("segment", role_name="main")),
            "core.dim_customer.segment",
            "Only a foreign key has a role name.",
        ),
        (  # 7: the key DAWAM scaffolds
            with_columns(customer(), column_of("dim_customer_key", "nk")),
            "core.dim_customer.dim_customer_key",
            "DAWAM adds a column named dim_customer_key",
        ),
        (  # 8: an SCD2 housekeeping column
            with_columns(customer(), column_of("scd_valid_from")),
            "core.dim_customer.scd_valid_from",
            "DAWAM adds a column named scd_valid_from",
        ),
    ],
)
def test_a_rule_apply_enforces_is_a_problem_naming_the_table_and_column(
    staged, table, where, message
):
    model_tables = [table, sales()] if table["kind"] == "dimension" else [customer(), table]

    found = problems(staged, model_tables)

    assert has_problem(found, where, message), found


def test_two_foreign_keys_to_one_dimension_need_role_names(staged):
    def dates(opened: str | None, resolved: str | None) -> dict[str, Any]:
        return with_columns(
            sales(),
            column_of("opened", "fk", references="date", role_name=opened),
            column_of("resolved", "fk", references="date", role_name=resolved),
        )

    found = problems(staged, [customer(), dates(None, None)])
    assert has_problem(found, "core.fact_sales.resolved", "give each a role name"), found

    planned = plan(staged, [customer(), dates("opened", "resolved")])

    fact = next(i for i in planned.items if i.label == "core.fact_sales")
    names = [c["name"] for c in fact.payload["columns"]]
    assert {"opened_date_key", "resolved_date_key"} <= set(names)
    apply_plan(staged, planned)


def as_is(roles: RoleClients, of: str, **overrides: Any) -> dict[str, Any]:
    """An existing table as a regeneration describes it unchanged: by handle, with its
    columns by handle (DAWAM's own left out)."""
    table = next(t for t in existing(roles) if t["name"] == of)
    spec = {
        k: v
        for k, v in {
            "handle": table["handle"],
            "layer": table["layer"],
            "name": table["name"],
            "kind": table["kind"],
            "description": table.get("description"),
            "grain": table.get("grain"),
            "fact_type": table.get("fact_type"),
            "is_aggregate": table.get("is_aggregate"),
            "scd_type": table.get("scd_type"),
            "columns": [
                {
                    k: v
                    for k, v in {
                        "handle": c["handle"],
                        "name": c["name"],
                        "data_type": c["type"],
                        "role": c["role"],
                        "additivity": c.get("additivity"),
                        "references": c.get("references"),
                        "role_name": c.get("role_name"),
                    }.items()
                    if v is not None
                }
                for c in table["columns"]
                if c["role"] != "sk" or table["kind"] == "fact"
            ],
        }.items()
        if v is not None
    }
    return spec | overrides


def numeric(name: str, role: str = "attribute", **extra: Any) -> dict[str, Any]:
    return {"name": name, "data_type": {"type": "integer"}, "role": role} | extra


def account(**overrides: Any) -> dict[str, Any]:
    return {
        "layer": "core",
        "name": "dim_account",
        "kind": "dimension",
        "columns": [
            column_of("account_no", "nk"),
            column_of("tier", scd_type_override=2),  # SCD2 history on a type-1 dimension
        ],
    } | overrides


def bridge(**overrides: Any) -> dict[str, Any]:
    return {
        "layer": "core",
        "name": "bridge_account_customer",
        "kind": "bridge",
        "columns": [
            numeric("account_key", "fk", references="dim_account"),
            numeric("customer_key", "fk", references="dim_customer"),
            numeric("share_pct"),
        ],
    } | overrides


VARIED = {
    "role-playing dates": lambda: [
        customer(),
        with_columns(
            sales(),
            numeric("opened", "fk", references="date", role_name="opened"),
            numeric("closed", "fk", references="date", role_name="closed"),
        ),
    ],
    "a bridge and an SCD2 override": lambda: [customer(), account(), bridge(), sales()],
    "a Mart fact on a conformed Core dimension": lambda: [
        customer(),
        sales(),
        sales(name="fact_returns"),
        mart_sales(),
    ],
}


@pytest.mark.parametrize("name", list(VARIED))
def test_a_plan_applies_cleanly_through_the_handlers(staged, name):
    planned = plan(staged, VARIED[name]())

    apply_plan(staged, planned)

    assert {i.label.split(" (")[0] for i in planned.items if i.operation == "create"} <= set(
        tables(staged)
    )


def test_a_regeneration_with_update_items_applies_cleanly(staged):
    apply_plan(staged, plan(staged, [customer(), sales()]))
    dim = as_is(staged, "dim_customer", description="Customers, renamed.", name="dim_client")
    dim["columns"].append(column_of("segment"))

    planned = plan(staged, [dim, as_is(staged, "fact_sales"), sales(name="fact_returns")])

    assert {i.operation for i in planned.items} == {"create", "update"}
    apply_plan(staged, planned)
    assert "segment" in {c["name"] for c in tables(staged)["core.dim_client"]["columns"]}


def test_a_rule_nobody_listed_still_stops_the_plan_through_the_dry_run(staged, monkeypatch):
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ApiError(422, "invalid_model", "The handler refused.", {"column": "city"})

    monkeypatch.setattr(DwTableHandler, "_create", refuse)

    found = problems(staged, [customer()])

    assert found == ["core.dim_customer.city: The handler refused."]


COUNTED = (
    "dw_tables",
    "dw_columns",
    "table_mappings",
    "mapping_branches",
    "column_mappings",
    "lineage_edges",
    "audit_entries",
    "activity_events",
    "score_runs",
)


def counts(roles: RoleClients) -> dict[str, int]:
    """A deliberate storage-property check: planning must write nothing anywhere."""
    with roles.app.state.engine.connect() as connection:
        return {
            t: connection.execute(sa.text(f"select count(*) from {t}")).scalar_one()
            for t in COUNTED
        }


def test_the_dry_run_leaves_no_trace_and_asks_for_no_score(staged, monkeypatch):
    requested: list[Any] = []  # a score asked for now would run later, in the background
    monkeypatch.setattr(ScoreScheduler, "request", lambda _self, w: requested.append(w))
    before = counts(staged)

    plan(staged, [customer(), sales(), mart_sales(), sales(name="fact_returns")])
    plan(staged, [customer(), sales()])  # again, in one job

    assert counts(staged) == before
    assert requested == []


def test_the_dry_run_releases_its_locks_before_planning_goes_on(staged, monkeypatch):
    apply_plan(staged, plan(staged, [customer(), sales()]))
    dry_run = _Planner._dry_run
    locked: list[int] = []

    def then_lock(self: Any, items: Any) -> set[str]:
        left = dry_run(self, items)
        # Planning's session is still open: the rows the dry run touched must be free.
        with staged.app.state.engine.connect() as connection:
            for table in ("data_warehouses", "dw_tables", "dw_columns"):
                rows = connection.execute(sa.text(f"select id from {table} for update nowait"))
                locked.append(len(rows.all()))
        return left

    monkeypatch.setattr(_Planner, "_dry_run", then_lock)

    plan(staged, [again(staged, description="Regenerated."), as_is(staged, "fact_sales")])

    assert len(locked) == 3 and all(locked)


def test_the_dry_run_runs_no_commit_hook(staged):
    """A released savepoint runs the session's commit hooks, and the score trigger then
    waited forever, from another connection, on the rows the dry run held."""
    released: list[Session] = []

    def on_commit(session: Session) -> None:
        if session.in_nested_transaction():
            released.append(session)
            raise AssertionError("the dry run released a savepoint")

    sa.event.listen(Session, "before_commit", on_commit)
    try:
        plan(staged, [customer(), sales(), mart_sales(), sales(name="fact_returns")])
    finally:
        sa.event.remove(Session, "before_commit", on_commit)

    assert released == []


def test_new_core_and_mart_tables_get_dawams_audit_columns(staged):
    apply_plan(
        staged, plan(staged, [customer(), sales(), sales(name="fact_returns"), mart_sales()])
    )

    for name in ("core.dim_customer", "core.fact_sales", "mart.fact_daily_sales"):
        audit = [
            (c["name"], c["is_system"])
            for c in tables(staged)[name]["columns"]
            if c["role"] == "audit"
        ]
        assert audit == [("dw_created_ts", True), ("dw_updated_ts", True), ("source_system", True)]


def test_audit_column_names_follow_the_naming_rules(staged):
    # The Staging audit names (source_system_column) lock once Staging Tables exist (#620),
    # as they do here; the Core and Mart ones are still free until a Core table exists.
    current = staged.client("editor").get(dw(staged)).json()
    rules = current["naming_rules"] | {
        "created_ts_column": "etl_created",
        "updated_ts_column": "etl_updated",
    }
    response = staged.client("editor").patch(
        dw(staged), json={"version": current["version"], "naming_rules": rules}
    )
    assert response.status_code == 200, response.text

    apply_plan(staged, plan(staged, [customer()]))

    columns = tables(staged)["core.dim_customer"]["columns"]
    assert [c["name"] for c in columns if c["role"] == "audit"] == [
        "etl_created",
        "etl_updated",
        current["naming_rules"]["source_system_column"],
    ]


def test_a_warehouse_saved_before_the_new_rules_uses_their_defaults(staged):
    with staged.app.state.engine.begin() as connection:  # as stored before the change
        connection.execute(
            sa.text(
                "update data_warehouses set naming_rules = naming_rules::jsonb "
                "- 'created_ts_column' - 'updated_ts_column' where workspace_id = :w"
            ),
            {"w": staged.workspace_id},
        )

    read = staged.client("viewer").get(dw(staged)).json()["naming_rules"]
    assert read["created_ts_column"] == "dw_created_ts"
    assert read["updated_ts_column"] == "dw_updated_ts"
    assert inputs(staged)["dawam_adds"]["every_core_and_mart_table"] == [
        "dw_created_ts",
        "dw_updated_ts",
        "source_system",
    ]
    apply_plan(staged, plan(staged, [customer()]))
    columns = tables(staged)["core.dim_customer"]["columns"]
    assert "dw_created_ts" in {c["name"] for c in columns}


def test_an_audit_column_the_model_adds_is_a_problem(staged):
    found = problems(
        staged,
        [with_columns(customer(), column_of("loaded_at", "audit")), sales()],
    )

    assert has_problem(found, "core.dim_customer.loaded_at", "DAWAM adds the audit columns"), found


def test_dawam_names_foreign_keys_after_the_keys_they_point_to(staged):
    long_role = "r" * 60
    fact = with_columns(
        sales(),
        column_of("long_one", "fk", references="date", role_name=long_role),
    )

    planned = plan(staged, [customer(), fact])

    payload = next(i for i in planned.items if i.label == "core.fact_sales").payload
    by_ref = {c["name"]: c for c in payload["columns"]}
    # Plain, to a dimension of the same plan, and with a role name.
    assert {"dim_customer_key", "order_date_date_key"} <= set(by_ref)
    # Over PostgreSQL's 63 bytes: shortened with the stable hash and flagged.
    [long] = [c for c in payload["columns"] if c["name"].startswith("rrr")]
    assert len(long["name"]) == 63 and long["name"][-7] == "_"
    assert long["review_flags"][0]["code"] == "truncated"
    assert any(n.code == "foreign_key_named" for n in planned.notes)
    apply_plan(staged, planned)
    fact_columns = {c["name"]: c for c in tables(staged)["core.fact_sales"]["columns"]}
    assert fact_columns[long["name"]]["review_flags"][0]["code"] == "truncated"


def test_a_foreign_key_name_that_collides_is_a_problem(staged):
    fact = sales()
    fact["columns"] = [column_of("dim_customer_key"), *fact["columns"]]

    found = problems(staged, [customer(), fact])

    assert has_problem(found, "core.fact_sales.customer_key", "DAWAM names this foreign key"), found


def test_is_conformed_is_derived_from_the_references(staged):
    one = plan(staged, [customer(is_conformed=True), sales()])
    two = plan(staged, [customer(is_conformed=False), sales(), sales(name="fact_returns")])

    def flag(planned: GenerationPlan) -> bool:
        return next(i for i in planned.items if i.label == "core.dim_customer").payload[
            "is_conformed"
        ]

    assert flag(one) is False  # one table references it; the model's True is ignored
    assert flag(two) is True  # two tables do; the model's False is ignored


def test_a_core_dimension_only_a_mart_table_references_is_allowed(staged):
    planned = plan(staged, [customer(), mart_sales()])

    assert any(i.payload.get("name") == "fact_daily_sales" for i in planned.items)


def test_a_new_foreign_key_to_a_dimension_the_table_already_references_is_a_problem(
    staged, model, fake_llm
):
    generate_first(staged, fake_llm)
    fact = next(t for t in existing(staged) if t["name"] == "fact_sales")
    home = {**sales()["columns"][0], "name": "home_customer_key", "role_name": "home"}

    found = problems(staged, [{**sales(), "handle": fact["handle"], "columns": [home]}])

    assert has_problem(
        found, "core.fact_sales.home_customer_key", "already references dim_customer"
    )


def test_role_playing_foreign_keys_with_two_roles_are_allowed(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fact = next(t for t in existing(staged) if t["name"] == "fact_sales")
    ship = {**sales()["columns"][1], "name": "ship_date_key", "role_name": "ship_date"}

    planned = plan(staged, [{**sales(), "handle": fact["handle"], "columns": [ship]}])

    assert any(i.payload.get("role_name") == "ship_date" for i in planned.items)


def test_a_hand_edited_is_conformed_is_kept(app, services, staged, model, fake_llm):
    dim = generate_first(staged, fake_llm)["core.dim_customer"]
    response = staged.client("editor").patch(
        f"{dw(staged)}/tables/{dim['id']}", json={"version": dim["version"], "is_conformed": True}
    )
    assert response.status_code == 200, response.text

    planned = plan(staged, [again(staged)])

    assert planned.items == []  # derived False, but the member's True stands
    assert tables(staged)["core.dim_customer"]["is_conformed"] is True


def test_a_core_fact_foreign_key_needs_a_lookup_except_to_the_date_dimension(staged):
    fact = sales()
    fact["columns"][0] = {k: v for k, v in fact["columns"][0].items() if k != "lookup"}

    found = problems(staged, [customer(), fact])

    assert has_problem(found, "core.fact_sales.customer_key", "gives a `lookup`"), found
    # The reason names the dimension, its natural keys and the shape, so a fix round can act.
    assert has_problem(found, "core.fact_sales.customer_key", "core.dim_customer"), found
    assert has_problem(found, "core.fact_sales.customer_key", '"nk_inputs"'), found
    assert not any(p.startswith("core.fact_sales.order_date_key") for p in found)


def test_an_existing_hand_made_design_regenerates_and_gains_dawams_audit_columns(staged):
    from tests.warehouse.test_core_mart_model import column, dimension, fact

    dim = dimension(staged, scd_type=1)
    sales_fact = fact(staged)
    with staged.app.state.engine.begin() as connection:  # made before DAWAM added them
        connection.execute(
            sa.text(
                "delete from dw_columns where is_system and role = 'audit' and table_id in (:a, :b)"
            ),
            {"a": dim["id"], "b": sales_fact["id"]},
        )
    for spec in (
        column_of("customer_no", "nk"),
        {"name": "dw_created_ts", "data_type": {"type": "timestamp"}, "role": "audit"},
        {"name": "valid_from", "data_type": {"type": "timestamp"}, "role": "audit"},
    ):
        column(staged, dim["id"], **spec)
    column(
        staged,
        sales_fact["id"],
        name="customer_sk",
        data_type={"type": "bigint"},
        role="fk",
        references_table_id=dim["id"],
    )
    read = {t["name"]: t for t in existing(staged)}
    # The member's own audit column is theirs, not one DAWAM added.
    assert "dw_created_ts" not in read["dim_customer"]["dawam_columns"]
    as_is = [
        {
            k: v
            for k, v in {
                "handle": t["handle"],
                "layer": t["layer"],
                "name": t["name"],
                "kind": t["kind"],
                "grain": t.get("grain"),
                "fact_type": t.get("fact_type"),
                "scd_type": t.get("scd_type"),
                "columns": [
                    {
                        "handle": c["handle"],
                        "name": c["name"],
                        "data_type": c["type"],
                        "role": c["role"],
                        "references": c.get("references"),
                    }
                    for c in t["columns"]
                    if c["role"] != "sk"
                ],
            }.items()
            if v is not None
        }
        for t in read.values()
    ]

    planned = plan(staged, as_is)

    assert {i.key[:2] for i in planned.items} == {"a:"}  # only DAWAM's audit columns
    assert any(
        n.code == "audit_column_kept" and n.object == "core.dim_customer.dw_created_ts"
        for n in planned.notes
    )
    apply_plan(staged, planned)
    after = tables(staged)
    dim_names = [c["name"] for c in after["core.dim_customer"]["columns"]]
    assert dim_names.count("dw_created_ts") == 1 and "valid_from" in dim_names
    assert {"dw_updated_ts", "source_system"} <= set(dim_names)
    fact_names = [c["name"] for c in after["core.fact_sales"]["columns"]]
    assert "customer_sk" in fact_names  # kept by handle: its name stays
    assert {"dw_created_ts", "dw_updated_ts", "source_system"} <= set(fact_names)


def test_the_inputs_list_the_columns_dawam_adds(app, services, staged, model, fake_llm):
    adds = inputs(staged)["dawam_adds"]
    assert adds["dimension"]["key"] == "<table name>_key"
    assert adds["dimension"]["history_columns"] == [
        "scd_valid_from",
        "scd_valid_to",
        "scd_current_flag",
        "row_hash",
    ]
    assert adds["bridge"]["key"] == "<table name>_group_key"
    assert adds["every_core_and_mart_table"] == ["dw_created_ts", "dw_updated_ts", "source_system"]
    assert "foreign_key_names" in adds and "is_conformed" in adds

    generate_first(staged, fake_llm)

    dim = next(t for t in inputs(staged)["existing"] if t["name"] == "dim_customer")
    assert set(dim["dawam_columns"]) == {
        "dim_customer_key",
        "scd_valid_from",
        "scd_valid_to",
        "scd_current_flag",
        "row_hash",
        "dw_created_ts",
        "dw_updated_ts",
        "source_system",
    }


# -- review round 1 (#617) ----------------------------------------------------------------


def delete_table(roles: RoleClients, name: str) -> None:
    response = roles.client("owner").delete(f"{dw(roles)}/tables/{tables(roles)[name]['id']}")
    assert response.status_code == 204, response.text


def conformed(roles: RoleClients, name: str = "core.dim_customer") -> bool:
    return tables(roles)[name]["is_conformed"]


def region() -> dict[str, Any]:
    return {
        "layer": "mart",
        "name": "dim_region",
        "kind": "dimension",
        "columns": [column_of("region_code", "nk")],
    }


def test_a_dimension_stops_being_conformed_after_the_mart_moves_its_reference(staged):
    apply_plan(staged, plan(staged, [customer(), sales(), mart_sales()]))
    assert conformed(staged)
    mart = as_is(staged, "fact_daily_sales")
    for column in mart["columns"]:
        if column["role"] == "fk":
            column["references"] = "mart.dim_region"  # kept by handle, pointed elsewhere

    planned = plan(
        staged,
        [as_is(staged, "dim_customer"), as_is(staged, "fact_sales"), region(), mart],
    )

    assert planned.items[-1].key.endswith(":unconform")  # after the Mart item
    apply_plan(staged, planned)
    assert conformed(staged) is False


def test_a_deleted_mart_table_does_not_keep_a_dimension_conformed(staged):
    apply_plan(staged, plan(staged, [customer(), sales(), mart_sales()]))
    delete_table(staged, "mart.fact_daily_sales")

    planned = plan(staged, [as_is(staged, "dim_customer"), as_is(staged, "fact_sales")])

    apply_plan(staged, planned)
    assert conformed(staged) is False


def test_a_mart_run_lets_mart_reference_a_core_dimension_not_conformed(staged):
    from tests.warehouse.test_core_mart_model import column, fact

    apply_plan(staged, plan(staged, [customer(), sales()]))
    other = fact(staged, name="fact_visits")  # by hand: derived conformed, stored not
    column(
        staged,
        other["id"],
        name="dim_customer_key",
        data_type={"type": "bigint"},
        role="fk",
        references_table_id=tables(staged)["core.dim_customer"]["id"],
    )
    fact(staged, name="fact_m", layer="mart")
    mart = with_columns(
        as_is(staged, "fact_m"), numeric("customer_key", "fk", references="core.dim_customer")
    )

    # A Mart table may reference a Core dimension whatever its stored flag.
    planned = plan(staged, [mart], layer="mart")
    assert planned.items


def problems_of(roles: RoleClients, model_tables: list[dict[str, Any]], **kwargs: Any) -> list:
    with pytest.raises(ApiError) as caught:
        plan(roles, model_tables, **kwargs)
    assert caught.value.code == "invalid_generation"
    return caught.value.details["problems"]


def test_a_whole_regeneration_recomputes_a_generated_dimensions_flag(staged):
    apply_plan(staged, plan(staged, [customer(), sales()]))
    dim_id = tables(staged)["core.dim_customer"]["id"]

    planned = plan(
        staged,
        [as_is(staged, "dim_customer"), as_is(staged, "fact_sales"), sales(name="fact_returns")],
    )

    [item] = [i for i in planned.items if i.key == f"u:{dim_id}"]
    assert item.payload["is_conformed"] is True and item.is_conflict is False


def test_a_hand_made_dimensions_flag_is_never_changed(staged):
    from tests.warehouse.test_core_mart_model import column, dimension

    dim = dimension(staged)
    column(staged, dim["id"], **column_of("customer_no", "nk"))

    planned = plan(staged, [sales(), sales(name="fact_returns")])  # derived conformed

    assert not any("is_conformed" in i.payload for i in planned.items if i.object_id == dim["id"])
    apply_plan(staged, planned)
    assert conformed(staged) is False


def test_the_built_in_date_dimension_gets_no_audit_columns(staged):
    apply_plan(staged, plan(staged, [customer(), sales()]))  # generation adds it
    by_generation = tables(staged)["core.dim_date"]
    response = staged.client("editor").post(f"{dw(staged)}/tables/generated", json={"kind": "time"})
    assert response.status_code == 201, response.text

    for detail in (by_generation, response.json()):
        assert not [c for c in detail["columns"] if c["role"] == "audit"]


# -- one run per Layer, and stale dependencies (review of #678) ------------------------------


def queued_generation(roles: RoleClients):
    """The DW generation jobs on a queue no worker reads: a started run stays queued."""
    from dawam.modules.assistant import build_assistant_service

    state = roles.app.state
    queue = QueuedJobRunner()
    queue.register(DW_GENERATE_JOB, lambda params, ctx: None)
    return build_assistant_service(
        state.engine,
        state.settings,
        state.services.clock,
        jobs=queue,
        storage=state.storage,
        document_search=state.document_search,
        llm_adapters=state.services.llm_adapters,
    ).dw_generation()


def test_two_starts_at_once_queue_one_run(staged, model):
    from concurrent.futures import ThreadPoolExecutor

    jobs = queued_generation(staged)

    def start() -> str:
        try:
            return str(jobs.start(staged.user("editor"), staged.workspace_id, "core").id)
        except ApiError as exc:
            return exc.code

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(lambda _: start(), range(2)))

    assert outcomes.count("dw_generation_running") == 1
    assert len([o for o in outcomes if o != "dw_generation_running"]) == 1


def test_a_core_facts_foreign_key_shows_its_lookup_read_only(staged, model, fake_llm):
    fact = generate_first(staged, fake_llm)["core.fact_sales"]

    columns = {c["name"]: c for c in fact["columns"]}
    assert columns["dim_customer_key"]["lookup"] == {
        "nk_inputs": [f"{CUSTOMERS}.customer_no"],
        "as_of_input": f"{ORDERS}.order_date",
    }
    assert columns["order_date_date_key"]["lookup"] is None  # the date key needs none
    dim = tables(staged)["core.dim_customer"]
    assert all(c["lookup"] is None for c in dim["columns"])


# -- names follow the naming rules; Mart builds on Core, never copies it ---------------------


def test_names_that_break_naming_rules_are_flagged(staged):
    planned = plan(
        staged,
        [
            customer(columns=[*customer()["columns"], numeric("Region")]),
            sales(name="agg_sales"),
        ],
    )

    rows = {i.payload.get("name"): i.payload for i in planned.items if i.operation == "create"}
    assert any(
        "A fact name should start with 'fact_'" in f["message"]
        for f in rows["agg_sales"]["review_flags"]
    )
    region = next(c for c in rows["dim_customer"]["columns"] if c["name"] == "Region")
    assert any("lower case" in f["message"] for f in region["review_flags"])


def test_a_mart_dimension_that_may_copy_a_core_one_is_flagged(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    copy = customer(layer="mart")

    planned = plan(staged, [copy, mart_sales()], layer="mart")

    row = next(i for i in planned.items if i.label == "mart.dim_customer")
    assert any(
        "Core already has core.dim_customer" in f["message"] for f in row.payload["review_flags"]
    )


def test_a_mart_fact_may_reference_a_core_dimension_that_is_not_conformed_yet(
    staged, model, fake_llm
):
    generate_first(staged, fake_llm)
    assert tables(staged)["core.dim_customer"]["is_conformed"] is False  # one fact uses it

    job = run(staged, fake_llm, [mart_sales()], layer="mart")

    assert job["status"] == "succeeded", job["error"]
    accept_all(staged, "mart")
    assert tables(staged)["core.dim_customer"]["is_conformed"] is True


def test_kpi_gaps_list_redesign_marks_waiting_suggestions_and_missing_columns():
    from types import SimpleNamespace as Ns

    from dawam.modules.assistant.dw_generation import ScopedDwTools

    kpis = [
        Ns(
            id=1,
            name="Marked",
            link_status="needs_redesign",
            feasibility=None,
            not_computable_note="n",
            not_computable_tables=["stg_crm_complaints"],
        ),
        Ns(
            id=2,
            name="Waiting",
            link_status="not_linked",
            feasibility=None,
            not_computable_note=None,
            not_computable_tables=[],
        ),
        Ns(
            id=3,
            name="Failing",
            link_status="supported",
            feasibility="needs_data",
            not_computable_note=None,
            not_computable_tables=[],
        ),
        Ns(
            id=4,
            name="Fine",
            link_status="supported",
            feasibility="computable",
            not_computable_note=None,
            not_computable_tables=[],
        ),
    ]
    waiting = Ns(
        kpi_id=2,
        cannot_compute_reason="needs_redesign",
        cannot_compute_note="m",
        staging_tables=["stg_crm_campaigns"],
    )
    tools = ScopedDwTools(
        None,
        generation=None,
        kpis=None,
        user=None,
        workspace_id=None,
        layer="core",
        link_suggestions=Ns(waiting=lambda *_: [waiting]),
    )

    gaps = tools._gaps(kpis)

    assert [(g["kpi"], g["why"]) for g in gaps] == [
        ("Marked", "needs_redesign"),
        ("Waiting", "needs_redesign"),
        ("Failing", "check_failing_needs_data"),
    ]
    assert gaps[1]["staging_tables"] == ["stg_crm_campaigns"]


def test_limited_mode_rejects_an_action_without_its_details():
    schema = _spec().parameters

    def errors(action: dict[str, Any]) -> list[str]:
        return validate({"actions": [action]}, schema)

    assert errors({"action": "add_column", "target": "core.x.y", "why": "w"})
    assert errors({"action": "add_index", "target": "core.x"})
    assert errors({"action": "update_table", "target": "core.x", "table": {}})
    complete = {"data_type": {"type": "string"}, "role": "attribute"}
    assert not errors({"action": "add_column", "target": "core.x.y", "column": complete})
