"""The read tools each agent job gets (DW generation, mapping drafts, KPI suggestions, the
supervisor's specialists): the tool sets, the Workspace's data-sharing and web settings still
gating them, the mapping drafts' self-check with at most 2 fix rounds, and DW generation
reading the AI review and the failing Checks first. The model is the scripted fake provider."""

from __future__ import annotations

import uuid
from datetime import timedelta

from dawam.modules.assistant.internal.supervisor import SPECIALISTS
from dawam.modules.llm import Reply
from dawam.modules.warehouse.validation_service import Problem, ValidationReport, ValidationService
from tests.assistant import test_draft_mappings as mappings
from tests.assistant.test_chat import tool
from tests.assistant.test_cross_system_kpi_suggest_job import run as run_dw_kpi_job
from tests.assistant.test_draft_mappings import CUSTOMER, customer_draft
from tests.assistant.test_generate_dw import (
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


def invalid(monkeypatch, *reports: list[str]) -> list[int]:
    """Validation answers each call with the next of ``reports`` (the last one repeats): the
    messages of errors on ``core.dim_customer``. Returns the list of its calls."""
    calls: list[int] = []

    def run_validation(self, user, workspace_id):
        messages = reports[min(len(calls), len(reports) - 1)]
        calls.append(len(messages))
        problems = [
            Problem("error", "bad_sql", m, uuid.uuid4(), "dim_customer", "core") for m in messages
        ]
        return ValidationReport(problems, len(problems), 0, None)  # type: ignore[arg-type]

    monkeypatch.setattr(ValidationService, "run_validation", run_validation)
    return calls


def drafts(*times: int) -> list[Reply]:
    replies = []
    for n in range(len(times)):
        replies += [
            Reply(tool_calls=(tool("draft_mappings", f"d{n}", drafts=[customer_draft()]),)),
            Reply(text="Drafted."),
        ]
    return replies


def test_a_draft_that_fails_validation_is_fixed_in_the_next_round_and_the_job_finishes(
    staged, model, fake_llm, monkeypatch
):
    mappings.generate_first(staged, fake_llm)
    calls = invalid(monkeypatch, ["SQL does not parse."], [])
    fake_llm.script(*drafts(1, 2))
    staged.app.state.services.clock.advance(timedelta(seconds=1))
    body = {"tables": [CUSTOMER]}

    assert (
        staged.client("editor").post(f"{dw(staged)}/mapping-drafts/core", json=body).status_code
        == 202
    )

    job = mappings.status(staged)["job"]
    assert job["status"] == "succeeded" and calls == [1, 0]
    assert "Still failing" not in job["outcome"]
    asked = [m.content for m in fake_llm.calls[-1].messages if m.role == "user"][
        -1
    ]  # the fix round
    assert "core.dim_customer: SQL does not parse." in asked


def test_a_draft_still_failing_after_two_fix_rounds_is_reported_in_the_summary(
    staged, model, fake_llm, monkeypatch
):
    mappings.generate_first(staged, fake_llm)
    calls = invalid(monkeypatch, ["SQL does not parse."])
    fake_llm.script(*drafts(1, 2, 3))
    staged.app.state.services.clock.advance(timedelta(seconds=1))
    body = {"tables": [CUSTOMER]}

    assert (
        staged.client("editor").post(f"{dw(staged)}/mapping-drafts/core", json=body).status_code
        == 202
    )

    job = mappings.status(staged)["job"]
    assert job["status"] == "succeeded" and len(calls) == 3  # the draft and two fix rounds
    assert "Still failing validation: core.dim_customer." in job["outcome"]
    assert mappings.suggested(staged)  # the drafts are still kept for the member
