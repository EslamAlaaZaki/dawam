"""The read tools each agent job gets (DW generation, mapping drafts, KPI suggestions, the
supervisor's specialists): the tool sets, the Workspace's data-sharing and web settings still
gating them, the mapping drafts' self-check with at most 2 fix rounds, and DW generation
reading the AI review and the failing Checks first. The model is the scripted fake provider."""

from __future__ import annotations

import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from dawam.modules.assistant.internal.supervisor import SPECIALISTS
from dawam.modules.llm import Reply
from dawam.modules.warehouse.mapping_service import aggregate_errors
from tests.assistant import test_draft_mappings as mappings
from tests.assistant.test_chat import tool
from tests.assistant.test_cross_system_kpi_suggest_job import run as run_dw_kpi_job
from tests.assistant.test_draft_mappings import CUSTOMER, customer_draft
from tests.assistant.test_generate_dw import (
    CUSTOMERS,
    as_actions,
    customer,
    dw,
    run,
    sales,
    status,
)
from tests.assistant.test_generate_dw import staged as staged  # a fixture
from tests.assistant.test_jobs import model as model
from tests.assistant.test_kpi_suggest_job import other_system, scoped_system
from tests.assistant.test_kpi_suggest_job import run as run_kpi_job
from tests.assistant.test_source_tools import level
from tests.assistant.test_web_tools import configure
from tests.assistant.test_web_tools import network as network  # a fixture

DW_READS = {
    "search_workspace",
    "get_object",
    "get_relationships",
    "list_kpis",
    "get_schema",
    "workspace_overview",
    "find_columns",
    "get_checks",
    "get_ai_review",
}
GENERATE = {"generate_dw_schema"}
SHARED = {"get_profile", "search_documents"}
WEB = {"web_search", "web_fetch"}


def offered(fake_llm) -> set[str]:
    return {t.name for t in fake_llm.calls[0].tools}


def dw_job(roles, fake_llm) -> set[str]:
    fake_llm.calls.clear()
    job = run(roles, fake_llm, [])
    assert job["status"] == "succeeded", job["error"]
    return offered(fake_llm)


# -- tool sets and privacy ------------------------------------------------------------------


def test_dw_generation_gets_exactly_its_read_tools(staged, model, fake_llm, admin_client, network):
    level(staged, "samples")
    configure(admin_client)

    assert dw_job(staged, fake_llm) == DW_READS | GENERATE | SHARED | WEB


def test_dw_generation_without_shared_profiles_samples_or_web_has_no_such_tool(
    staged, model, fake_llm, admin_client, network
):
    level(staged, "none")

    assert dw_job(staged, fake_llm) == DW_READS | GENERATE

    level(staged, "profiles")
    assert dw_job(staged, fake_llm) == DW_READS | GENERATE | {"get_profile"}

    level(staged, "samples")  # the web is its own switch: the admin's
    assert dw_job(staged, fake_llm) == DW_READS | GENERATE | SHARED


def test_dw_generation_is_refused_profiles_the_workspace_does_not_share(staged, model, fake_llm):
    level(staged, "none")
    fake_llm.script(
        Reply(tool_calls=(tool("get_profile", "p", table_ids=[str(uuid.uuid4())]),)),
        Reply(text="Done."),
    )
    staged.app.state.services.clock.advance(timedelta(seconds=1))

    assert staged.client("editor").post(f"{dw(staged)}/generation/core").status_code == 202

    answers = [m.content for m in fake_llm.calls[-1].messages if m.role == "tool"]
    assert answers and "Refused" in answers[0] and "does not share profile" in answers[0]


def test_mapping_drafts_get_exactly_their_tools(staged, model, fake_llm):
    level(staged, "samples")
    mappings.generate_first(staged, fake_llm)
    fake_llm.calls.clear()

    mappings.run(staged, fake_llm, [customer_draft()], tables=[CUSTOMER])

    lookups = {
        "search_workspace",
        "get_object",
        "get_relationships",
        "list_kpis",
        "get_profile",
        "compare_objects",
        "find_columns",
        "get_checks",
        "run_validation",
        "search_documents",
    }
    assert offered(fake_llm) == lookups | {"draft_mappings"}


def test_mapping_drafts_have_no_profiles_without_the_workspace_sharing_them(
    staged, model, fake_llm
):
    mappings.generate_first(staged, fake_llm)
    level(staged, "none")
    fake_llm.calls.clear()

    mappings.run(staged, fake_llm, [customer_draft()], tables=[CUSTOMER])

    assert not offered(fake_llm) & ({"get_profile", "search_documents"} | WEB)


def test_kpi_suggestions_get_exactly_their_tools(roles, model, fake_llm, admin_client, network):
    level(roles, "samples")
    configure(admin_client)
    system = scoped_system(roles)
    kpi_tools = {
        "search_workspace",
        "get_object",
        "get_relationships",
        "list_kpis",
        "find_columns",
        "get_kpi_coverage",
        "suggest_kpis",
    }
    fake_llm.calls.clear()
    fake_llm.script(Reply(text="Nothing new fits."))

    run_kpi_job(roles, system)

    assert offered(fake_llm) == kpi_tools | SHARED | WEB


def test_the_cross_system_kpi_job_adds_the_workspace_overview(roles, model, fake_llm):
    scoped_system(roles)
    other_system(roles)
    level(roles, "none")
    fake_llm.calls.clear()
    fake_llm.script(Reply(text="Nothing new fits."))

    run_dw_kpi_job(roles)

    assert offered(fake_llm) == {
        "workspace_overview",
        "search_workspace",
        "get_object",
        "get_relationships",
        "list_kpis",
        "find_columns",
        "get_kpi_coverage",
        "suggest_kpis",
    }


def test_the_specialists_have_the_tools_the_jobs_need():
    modeler, mapper = SPECIALISTS["dw_modeler"].tools, SPECIALISTS["mapper"].tools

    assert {"get_checks", "get_ai_review", "get_kpi_coverage"} <= modeler
    assert {"run_validation", "compare_objects", "get_checks"} <= mapper


# -- DW generation reads the review and the Checks first ---------------------------------------


def test_dw_generation_reads_the_ai_review_and_the_checks_before_it_generates(
    staged, model, fake_llm
):
    fake_llm.script(
        Reply(tool_calls=(tool("get_ai_review", "a"), tool("get_checks", "c", layer="core"))),
        Reply(tool_calls=(tool("generate_dw_schema", "r"),)),
        Reply(
            tool_calls=(tool("generate_dw_schema", "g", actions=as_actions([customer(), sales()])),)
        ),
        Reply(text="Generated the model."),
    )
    staged.app.state.services.clock.advance(timedelta(seconds=1))

    assert staged.client("editor").post(f"{dw(staged)}/generation/core").status_code == 202

    assert status(staged)["job"]["status"] == "succeeded"
    called = [c.name for m in fake_llm.calls[-1].messages for c in (m.tool_calls or ())]
    assert called == ["get_ai_review", "get_checks", "generate_dw_schema", "generate_dw_schema"]
    seen = [m.content for m in fake_llm.calls[-1].messages if m.role == "tool"]
    assert seen[0] and not seen[0].startswith("Refused")  # a review read, not refused


# -- mapping drafts: the self-check --------------------------------------------------------------


def bad_draft() -> dict[str, Any]:
    draft = customer_draft()
    draft["branches"][0]["columns"][2]["sql_expression"] = f"{CUSTOMERS}.no_such_column"
    return draft


def start(roles) -> None:
    roles.app.state.services.clock.advance(timedelta(seconds=1))
    response = roles.client("editor").post(
        f"{dw(roles)}/mapping-drafts/core", json={"tables": [CUSTOMER]}
    )
    assert response.status_code == 202, response.text


def send(n: int, draft: dict[str, Any]) -> Reply:
    return Reply(tool_calls=(tool("draft_mappings", f"d{n}", drafts=[draft]),))


def test_a_draft_that_fails_its_check_is_fixed_in_the_next_round_and_the_job_finishes(
    staged, model, fake_llm
):
    mappings.generate_first(staged, fake_llm)
    fake_llm.script(send(0, bad_draft()), send(1, customer_draft()), Reply(text="Drafted."))

    start(staged)

    job = mappings.status(staged)["job"]
    assert job["status"] == "succeeded" and "skipped" not in job["outcome"]
    assert mappings.suggested(staged)  # the fixed branch is kept
    sent = [m.content for m in fake_llm.calls[-1].messages if m.role == "tool"]
    assert "no_such_column" in sent[0] and "skipped" in sent[0]  # the first answer went back


def test_a_draft_still_failing_after_two_fix_rounds_is_reported_in_the_summary(
    staged, model, fake_llm
):
    mappings.generate_first(staged, fake_llm)
    fake_llm.script(*(send(n, bad_draft()) for n in range(3)), Reply(text="Drafted."))

    start(staged)

    job = mappings.status(staged)["job"]
    assert job["status"] == "succeeded" and "1 skipped" in job["outcome"]
    sent = [m.content for m in fake_llm.calls[-1].messages if m.role == "tool"]
    # The draft and two fix rounds, each sent back with why.
    assert len(sent) == 3 and all("no_such_column" in m for m in sent[:2])


def test_a_draft_is_checked_for_the_group_by_gaps_validation_reports():
    branch = SimpleNamespace(
        name="Monthly",
        driving_input="core.fact_sales",
        joins="",
        filters="",
        group_by="core.fact_sales.region",
        having=None,
    )
    outputs = [
        (1, "region", "direct", "core.fact_sales.region"),
        (2, "city", "direct", "core.fact_sales.city"),
        (3, "total", "derived", "SUM(core.fact_sales.amount)"),
    ]

    errors = aggregate_errors(True, "postgresql", branch, outputs)

    assert [(e["code"], e["column_name"]) for e in errors] == [("not_in_group_by", "city")]
    assert aggregate_errors(False, "postgresql", branch, outputs) == []


def test_a_per_system_kpi_job_sees_the_coverage_of_its_own_systems_kpis_only(
    roles, model, fake_llm
):
    system = scoped_system(roles)
    crm = other_system(roles)
    owner = roles.client("owner")
    for name, source in (("Own KPI", system), ("Crm KPI", crm)):
        response = owner.post(
            f"/api/v1/workspaces/{roles.workspace_id}/kpis",
            json={"name": name, "definition": "x", "source_system_id": source},
        )
        assert response.status_code == 201, response.text
    fake_llm.calls.clear()
    fake_llm.script(
        Reply(tool_calls=(tool("get_kpi_coverage", system_id=crm),)),
        Reply(text="Nothing new fits."),
    )

    run_kpi_job(roles, system)

    seen = fake_llm.calls[1].messages[-1].content or ""
    assert "Own KPI" in seen and "Crm KPI" not in seen
