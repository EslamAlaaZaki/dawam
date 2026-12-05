"""The mapping job's skips (#702): the branch is the unit of a skip, so an invalid branch is
skipped whole with its dependents and the rest is kept; up to 3 fix rounds per table send back
only the skipped ones; what stays skipped is stored for the Layer's Skipped list. Waiting
suggestions are re-checked on read (Out of date), and a change over a member's edit says so."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import sqlalchemy as sa

from dawam.modules.assistant.mapping_drafts import NO_NAME, ScopedMappingTools
from dawam.modules.llm import LlmError, Reply
from dawam.modules.warehouse import MappingDraftService
from dawam.modules.warehouse.mapping_draft import DraftBranch, DraftColumn, DraftTable
from dawam.modules.workspaces import WorkspaceService
from tests.assistant.test_chat import tool
from tests.assistant.test_draft_mappings import (
    CUSTOMER,
    CUSTOMERS,
    accept,
    accept_all,
    customer_draft,
    mapping,
    run,
    sales_draft,
    status,
    suggested,
    two_systems,
)
from tests.assistant.test_generate_dw import ORDERS, dw, generate_first
from tests.assistant.test_generate_dw import staged as staged  # a fixture
from tests.assistant.test_jobs import model as model


def service(roles) -> MappingDraftService:
    state = roles.app.state
    return MappingDraftService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=state.services.clock)
    )


def plan(roles, *drafts: DraftTable):
    return service(roles).plan(roles.user("editor"), roles.workspace_id, list(drafts))


def shop(*columns: DraftColumn, name: str = "Shop", **fields: Any) -> DraftBranch:
    return DraftBranch(name, CUSTOMERS, columns=columns, **fields)


GOOD = (
    DraftColumn("customer_no", "direct", f"{CUSTOMERS}.customer_no"),
    DraftColumn("name", "direct", f"{CUSTOMERS}.name"),
    DraftColumn("city", "direct", f"{CUSTOMERS}.city"),
)


def skipped(roles, layer: str = "core") -> list[tuple[str, str, str]]:
    response = roles.client("editor").get(
        f"{dw(roles)}/skipped-actions", params={"source": "mapping", "layer": layer}
    )
    assert response.status_code == 200, response.text
    return [(s["action"], s["target"], s["reason"]) for s in response.json()["items"]]


def tools(roles) -> ScopedMappingTools:
    return ScopedMappingTools(
        None,
        drafts=service(roles),
        user=roles.user("editor"),
        workspace_id=roles.workspace_id,
        tables=[CUSTOMER, "core.fact_sales"],
    )


def send(t: ScopedMappingTools, *drafts: Any) -> str:
    outcome = t.execute("draft_mappings", {"drafts": list(drafts)})
    assert outcome.status == "ok", outcome.content
    return outcome.content


def bad_city(sql: str = f"{CUSTOMERS}.no_such_column") -> dict[str, Any]:
    draft = customer_draft()
    draft["branches"][0]["columns"][2]["sql_expression"] = sql
    return draft


# -- each branch on its own ---------------------------------------------------------------


def test_each_skip_family_skips_its_branch_whole_and_keeps_the_rest(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    result = plan(
        staged,
        DraftTable(
            "dim_customer",
            [
                shop(*GOOD),
                shop(*GOOD[:2], DraftColumn("no_column", "direct", "x"), name="NoColumn"),
                shop(DraftColumn("city", "direct", f"{CUSTOMERS}.nope"), name="NoSource"),
                shop(*GOOD, name="Twice"),
                shop(*GOOD, name="twice"),
                shop(*GOOD, name="BadFilter", filters="(("),
            ],
        ),
        DraftTable("dim_nowhere", [shop(*GOOD)]),
    )

    [table] = result.tables
    assert [b.values["name"] for b in table.branches] == ["Shop"]
    reasons = {s.target: s.reason for s in table.skipped}
    assert "no_column: the table has no such column" in reasons["core.dim_customer: NoColumn"]
    assert "nope" in reasons["core.dim_customer: NoSource"]
    assert "Two branches are called" in reasons["core.dim_customer: Twice"]
    assert "core.dim_customer: twice" in reasons
    assert "core.dim_customer: BadFilter" in reasons
    [(action, target, why)] = [(s.action, s.target, s.reason) for s in result.skipped]
    assert (action, target) == ("table", "dim_nowhere") and "no Core or Mart table" in why


def test_a_skipped_branch_skips_the_rule_that_combines_it(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    result = plan(
        staged,
        DraftTable(
            "dim_customer",
            [shop(*GOOD), shop(DraftColumn("city", "direct", "x.y"), name="Web")],
            integration_rule="The shop wins.",
            match_keys=["customer_no"],
        ),
    )

    [table] = result.tables
    assert table.rule is None
    assert [(s.action, s.reason) for s in table.skipped][-1] == (
        "rule",
        "Depends on a skipped action: branch Web.",
    )


def test_a_table_drafted_twice_is_skipped(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    result = plan(staged, DraftTable("dim_customer", [shop(*GOOD)]), DraftTable(CUSTOMER))

    assert result.tables == []
    assert [(s.action, s.target) for s in result.skipped] == [("table", CUSTOMER)]


def test_an_empty_first_answer_is_no_changes_only_for_a_mapped_table(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    [unmapped] = plan(staged, DraftTable("dim_customer")).tables
    assert [s.reason for s in unmapped.skipped] == ["The table has no branch yet: draft one."]

    run(staged, fake_llm, [customer_draft()])
    accept_all(staged)
    [mapped] = plan(staged, DraftTable("dim_customer")).tables
    assert mapped.branches == [] and mapped.skipped == ()


# -- fix rounds ----------------------------------------------------------------------------


def test_a_fix_round_sends_only_the_skipped_branch_and_keeps_the_rest(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    t = tools(staged)
    draft = two_systems()
    draft["branches"][1]["columns"][2]["sql_expression"] = f"{CUSTOMERS}.no_such_column"

    first = send(t, draft)

    assert "Depends on a skipped action: branch Web" in first and "fix round 1 of 3" in first
    fixed = {"table": "dim_customer", "branches": [customer_draft("Web")["branches"][0]]}
    send(t, fixed)  # the rule waiting on Web comes back with it
    [table] = t.planned.values()
    assert [b.values["name"] for b in table.branches] == ["Shop", "Web"]
    assert table.rule is not None and t.skips == []
    assert '"finished"' in send(t, customer_draft())  # a finished table is final


def test_fix_rounds_stop_on_the_same_skips_and_after_three(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    same = tools(staged)
    send(same, bad_city())
    send(same, bad_city())  # the same skips: the table is done
    assert '"finished"' in send(same, bad_city())

    capped = tools(staged)
    for n in range(4):  # the answer and three fix rounds, each skipping something new
        send(capped, bad_city(f"{CUSTOMERS}.missing_{n}"))
    assert '"finished"' in send(capped, bad_city())
    [skip] = capped.skips  # the last round's skip stays
    assert "missing_3" in skip.reason


def test_an_empty_fix_answer_withdraws_the_skipped_branches(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    for empty in ({"table": "dim_customer", "branches": []}, None):
        t = tools(staged)
        draft = customer_draft()
        draft["branches"].append(bad_city()["branches"][0] | {"name": "Web"})
        send(t, draft)
        assert len(t.skips) == 1
        send(t, *([empty] if empty else []))
        assert t.skips == []
        [table] = t.planned.values()
        assert [b.values["name"] for b in table.branches] == ["Shop"]


def test_a_malformed_field_skips_only_what_it_belongs_to(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    t = tools(staged)
    draft = customer_draft()
    draft["branches"].append({"name": "Web", "driving_input": CUSTOMERS, "columns": [{"x": 1}]})
    draft["match_keys"] = "customer_no"  # not a list

    send(t, draft, {"branches": []}, {"table": "dim_nowhere", "branches": []})

    shown = {(s.action, s.target): s.reason for s in t.skips}
    assert shown[("branch", "core.dim_customer: Web")].startswith("Malformed:")
    assert shown[("rule", "core.dim_customer")].startswith("Malformed:")
    assert shown[("table", NO_NAME)].startswith("Malformed:")
    assert shown[("table", "dim_nowhere")] == "Not a table of this run."
    [table] = t.planned.values()
    assert [b.values["name"] for b in table.branches] == ["Shop"]


# -- the job: stored skips, the outcome, Out of date ----------------------------------------


def test_the_job_stores_its_skips_and_a_clean_run_clears_them(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    job = run(staged, fake_llm, [bad_city()])

    assert job["status"] == "succeeded", job["error"]
    assert job["outcome"] == "0 suggestions, 1 skipped." and job["skipped"] == 1
    [(action, target, why)] = skipped(staged)
    assert (action, target) == ("branch", "core.dim_customer: Shop") and "no_such_column" in why

    job = run(staged, fake_llm, [customer_draft()])

    assert job["outcome"] == "1 suggestion." and skipped(staged) == []


def test_a_waiting_row_goes_out_of_date_when_its_branch_is_removed(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)
    run(staged, fake_llm, [customer_draft()])
    accept_all(staged)
    changed = customer_draft()
    changed["branches"][0]["columns"][1]["sql_expression"] = f"UPPER({CUSTOMERS}.name)"
    run(staged, fake_llm, [changed])
    [branch] = mapping(staged, core[CUSTOMER]["id"])["branches"]
    response = staged.client("editor").delete(
        f"{dw(staged)}/tables/{core[CUSTOMER]['id']}/mapping/branches/{branch['id']}"
    )
    assert response.status_code == 204, response.text

    [row] = suggested(staged)

    assert row["out_of_date"] == "The branch Shop was removed since."
    error = accept(staged, row["id"], 409).json()["error"]
    assert error["code"] == "suggestion_stale"
    assert status(staged)["job"]["outcome"] == "1 suggestion."


def test_a_malformed_head_is_cleared_once_its_table_is_drafted(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    t = tools(staged)

    send(t, {"table": "dim_customer", "branches": "Shop"})
    assert [(k.target, k.reason[:10]) for k in t.skips] == [("dim_customer", "Malformed:")]

    send(t, customer_draft())

    assert t.skips == []


def test_an_empty_fix_answer_keeps_a_gap_of_the_table(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    t = tools(staged)

    send(t, {"table": "dim_customer", "branches": []})
    send(t, {"table": "dim_customer", "branches": []})

    assert [k.reason for k in t.skips] == ["The table has no branch yet: draft one."]
    assert t.planned == {}  # not drafted


def test_drafting_a_table_twice_uses_no_fix_round(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    t = tools(staged)

    answer = send(t, customer_draft(), customer_draft())

    assert "Drafted twice in one answer" in answer and t.planned == {}
    for n in range(4):  # still the answer and three fix rounds
        assert '"finished"' not in send(t, bad_city(f"{CUSTOMERS}.missing_{n}"))
    assert '"finished"' in send(t, bad_city())


def failing(roles, fake_llm, *drafts: list[dict[str, Any]]) -> dict[str, Any]:
    """A run whose model sends ``drafts``, then fails."""
    fake_llm.script(
        *(
            Reply(tool_calls=(tool("draft_mappings", f"d{n}", drafts=d),))
            for n, d in enumerate(drafts)
        ),
        LlmError("auth", "The provider refused the API key."),
    )
    roles.app.state.services.clock.advance(timedelta(seconds=1))
    response = roles.client("editor").post(f"{dw(roles)}/mapping-drafts/core")
    assert response.status_code == 202, response.text
    return status(roles)["job"]


def test_a_failed_job_keeps_what_it_collected(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    assert failing(staged, fake_llm)["status"] == "failed"

    job = failing(staged, fake_llm, [customer_draft(), bad_city() | {"table": "fact_sales"}])

    assert job["status"] == "succeeded", job["error"]
    assert [r["table_name"] for r in suggested(staged)] == ["dim_customer"]
    assert [t for _, t, _ in skipped(staged)] == ["core.fact_sales: Shop"]


def test_a_one_table_run_keeps_the_other_tables_skips(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    sales = sales_draft()
    sales["branches"][0]["columns"][2]["sql_expression"] = f"{ORDERS}.no_amount"
    run(staged, fake_llm, [bad_city(), sales])
    assert {t for _, t, _ in skipped(staged)} == {
        "core.dim_customer: Shop",
        "core.fact_sales: Shop",
    }

    run(staged, fake_llm, [customer_draft()], tables=["dim_customer"])

    assert [t for _, t, _ in skipped(staged)] == ["core.fact_sales: Shop"]


def test_a_one_table_run_replaces_the_skips_about_no_table_of_the_layer(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    ghost = {**customer_draft(), "table": "ghost"}
    sales = sales_draft()
    sales["branches"][0]["columns"][2]["sql_expression"] = f"{ORDERS}.no_amount"
    run(staged, fake_llm, [customer_draft(), sales, ghost])
    assert {t for _, t, _ in skipped(staged)} == {"ghost", "core.fact_sales: Shop"}

    run(staged, fake_llm, [customer_draft(), ghost], tables=["dim_customer"])
    run(staged, fake_llm, [customer_draft()], tables=["dim_customer"])

    assert [t for _, t, _ in skipped(staged)] == ["core.fact_sales: Shop"]


def edited_change(roles, fake_llm, core) -> dict[str, Any]:
    """A waiting change to dim_customer.city, which a member edited by hand."""
    run(roles, fake_llm, [customer_draft()])
    accept_all(roles)
    [branch] = mapping(roles, core[CUSTOMER]["id"])["branches"]
    city = next(c for c in branch["columns"] if c["column_name"] == "city")
    response = roles.client("editor").put(
        f"{dw(roles)}/tables/{core[CUSTOMER]['id']}/mapping/branches/{branch['id']}"
        f"/columns/{city['column_id']}",
        json={
            "mapping_type": "derived",
            "sql_expression": f"UPPER({CUSTOMERS}.city)",
            "version": city["version"],
        },
    )
    assert response.status_code == 200, response.text
    run(roles, fake_llm, [customer_draft()])
    [row] = suggested(roles)
    return row


def test_a_legacy_conflict_row_reads_as_a_change_with_what_it_overwrites(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)
    row = edited_change(staged, fake_llm, core)
    with staged.app.state.engine.begin() as connection:  # a row stored before #702
        connection.execute(
            sa.text("update mapping_suggestions set kind = 'conflict' where id = :id"),
            {"id": row["id"]},
        )

    [legacy] = suggested(staged)

    assert legacy["kind"] == "change"
    assert legacy["overwrites"] == (
        "You edited the mapping type and SQL expression after the last run"
    )
    accept(staged, legacy["id"])


def test_a_rename_does_not_put_a_row_out_of_date(staged, model, fake_llm):
    core = generate_first(staged, fake_llm)
    row = edited_change(staged, fake_llm, core)
    [branch] = mapping(staged, core[CUSTOMER]["id"])["branches"]
    response = staged.client("editor").patch(
        f"{dw(staged)}/tables/{core[CUSTOMER]['id']}/mapping/branches/{branch['id']}",
        json={"version": branch["version"], "name": "Store"},
    )
    assert response.status_code == 200, response.text

    [now] = suggested(staged)

    assert now["id"] == row["id"] and now["out_of_date"] is None
    assert now["branch_name"] == "Store"
    accept(staged, now["id"])
