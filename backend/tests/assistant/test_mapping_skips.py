"""The mapping job's skips (#702): the branch is the unit of a skip, so an invalid branch is
skipped whole with its dependents and the rest is kept; up to 3 fix rounds per table send back
only the skipped ones; what stays skipped is stored for the Layer's Skipped list. Waiting
suggestions are re-checked on read (Out of date), and a change over a member's edit says so."""

from __future__ import annotations

from typing import Any

from dawam.modules.assistant.mapping_drafts import ScopedMappingTools
from dawam.modules.warehouse import MappingDraftService
from dawam.modules.warehouse.mapping_draft import DraftBranch, DraftColumn, DraftTable
from dawam.modules.workspaces import WorkspaceService
from tests.assistant.test_draft_mappings import (
    CUSTOMER,
    CUSTOMERS,
    accept,
    accept_all,
    customer_draft,
    mapping,
    run,
    status,
    suggested,
    two_systems,
)
from tests.assistant.test_generate_dw import dw, generate_first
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
    assert shown[("table", "")].startswith("Malformed:")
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
