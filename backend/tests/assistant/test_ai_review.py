"""The AI review of the whole Data Warehouse (spec §6.11, story 122): Run AI review (and the
Assistant's ``evaluate_dw``) start an ``ai_review`` job that makes one structured call to the
agent model; the server validates its area scores and findings and stores them as advice
that never touches the Checks score. The model is the scripted fake provider; jobs run
inline."""

from __future__ import annotations

import json
from datetime import timedelta

from dawam.modules.assistant import AI_REVIEW_JOB
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.llm import Reply
from dawam.modules.warehouse import evaluation_service
from dawam.modules.warehouse.evaluation_service import ai_score
from tests.assistant import test_chat
from tests.assistant.test_chat import ask, conversation, tool
from tests.assistant.test_source_tools import payload, use
from tests.kpis import test_kpi_links
from tests.kpis.test_kpis import created
from tests.roles import RoleClients
from tests.sources import test_extraction
from tests.sources.test_pii_value_scan import SENTINELS, seeded_system
from tests.sources.test_profiling import profile_tables
from tests.workspaces.test_archive_delete import archive

model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # a Data Warehouse with Core and Mart tables (a fixture)
scratch_source = test_extraction.scratch_source  # a scratch source database (a fixture)


def dw(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse"


def answer(area_scores: dict, *findings: dict) -> Reply:
    return Reply(text=json.dumps({"area_scores": area_scores, "findings": list(findings)}))


def finding(**fields) -> dict:
    return {
        "title": "Grain is ambiguous",
        "detail": "fact_loan's grain does not say whether it is per loan or per payment.",
        "category": "Ambiguous grain",
        "severity": "medium",
        "area": "core",
        "table_id": "",
        "suggestion": "State the grain as one row per loan.",
    } | fields


def run(roles: RoleClients, as_role="editor"):
    return roles.client(as_role).post(f"{dw(roles)}/evaluations")


def listed(roles: RoleClients, role="viewer") -> dict:
    response = roles.client(role).get(f"{dw(roles)}/evaluations")
    assert response.status_code == 200, response.text
    return response.json()


def code(response) -> str:
    return response.json()["error"]["code"]


def shown(fake_llm) -> dict:
    """What the AI was shown (the JSON inside the user turn's <data> tags)."""
    call = next(c for c in fake_llm.calls if c.kind == "chat")
    text = next(m.content for m in call.messages if m.role == "user")
    return json.loads(text.split("<data>\n", 1)[1].rsplit("\n</data>", 1)[0])


# -- the job -----------------------------------------------------------------------------


def test_the_job_stores_the_scores_and_findings_the_model_answered(
    roles: RoleClients, model, warehouse, fake_llm
):
    created(roles, name="Total loans", formula_text="sum of amount")
    fake_llm.script(
        answer(
            {
                "kpis": {"score": 58, "reason": "Total loans has no Formula SQL."},
                "core": {"score": 64, "reason": "The fact's grain is unclear."},
                "mart": {"score": 71, "reason": "Fine."},
            },
            finding(severity="low", title="Low one"),
            finding(severity="high", title="High one", table_id=warehouse["core"]["id"]),
        )
    )

    started = run(roles)

    assert started.status_code == 202, started.text
    job = roles.client("editor").get(f"/api/v1/jobs/{started.json()['job_id']}").json()
    assert (job["type"], job["status"], job["title"]) == (
        AI_REVIEW_JOB,
        "succeeded",
        "AI review: Data Warehouse",
    )
    seen = shown(fake_llm)
    assert [t["name"] for t in seen["layers"]["core"]] == ["fact_loan"]
    assert [t["name"] for t in seen["layers"]["mart"]] == ["mart_loan"]
    assert seen["kpis"] == [
        {
            "name": "Total loans",
            "formula_text": "sum of amount",
            "has_formula_sql": False,
            "links_a_measure": False,
        }
    ]
    page = listed(roles)
    [review] = page["items"]
    assert review["area_scores"] == {
        "kpis": {"score": 58, "reason": "Total loans has no Formula SQL."},
        "core": {"score": 64, "reason": "The fact's grain is unclear."},
        "mart": {"score": 71, "reason": "Fine."},
    }
    assert (review["score"], review["grade"]) == (64, "D")  # floor(193 / 3)
    assert [f["title"] for f in review["findings"]] == ["High one", "Low one"]
    assert review["findings"][0]["table"] == "core.fact_loan"
    assert (review["tables_read"], review["kpis_read"], review["truncated"]) == (2, 1, False)
    assert review["created_by"]["user_id"] == str(roles.user("editor").id)
    assert review["created_by"]["display_name"]
    assert page["running_job_id"] is None and page["last_failure_at"] is None


def test_the_server_validates_what_the_model_answered(
    roles: RoleClients, model, warehouse, fake_llm
):
    long_category = "A very long category label the AI made up here"
    fake_llm.script(
        answer(
            {
                "staging": {"score": 90, "reason": "No Staging tables: not scored."},
                "kpis": {"score": 90, "reason": "No KPIs: not scored."},
                "core": {"score": 81, "reason": "ok"},
                "mart": {"score": "high", "reason": "not a number"},
                "gold": {"score": 10, "reason": "no such area"},
            },
            finding(area="gold", title="Unknown area"),
            finding(severity="critical", title="Unknown severity"),
            finding(table_id="00000000-0000-0000-0000-000000000001", title="Foreign table"),
            finding(
                category=long_category,
                title="Kept",
                detail="Ask jane.doe@example.com about it.",
            ),
        )
    )

    assert run(roles).status_code == 202

    [review] = listed(roles)["items"]
    assert review["area_scores"] == {"core": {"score": 81, "reason": "ok"}}
    assert (review["score"], review["grade"]) == (81, "B")  # unscored areas are left out
    assert [f["title"] for f in review["findings"]] == ["Foreign table", "Kept"]
    foreign, kept = review["findings"]
    assert foreign["table_id"] is None and foreign["table"] is None
    assert kept["category"] == long_category[:40]
    assert "jane.doe@example.com" not in kept["detail"] and "redacted" in kept["detail"]


def test_an_infinite_score_is_dropped(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(
        answer(
            {
                "core": {"score": float("inf"), "reason": "infinite"},
                "mart": {"score": float("nan"), "reason": "not a number"},
            }
        )
    )

    assert run(roles).status_code == 202

    [review] = listed(roles)["items"]
    assert review["area_scores"] == {} and review["score"] is None


def test_a_larger_data_warehouse_is_read_in_part_and_marked_truncated(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(evaluation_service, "MAX_REVIEW_TABLES", 1)
    fake_llm.script(answer({"core": {"score": 70, "reason": "ok"}}))

    assert run(roles).status_code == 202

    seen = shown(fake_llm)
    assert seen["truncated"] is True
    assert sum(len(tables) for tables in seen["layers"].values()) == 1
    [review] = listed(roles)["items"]
    assert (review["tables_read"], review["truncated"]) == (1, True)


def test_the_model_never_sees_a_sample_or_profile_value(
    roles: RoleClients, model, warehouse, fake_llm, scratch_source
):
    system, tables = seeded_system(roles, scratch_source)
    profiled = profile_tables(
        roles, system, list(tables.values()), as_role="owner", keep_top_values=True
    )
    assert profiled.status_code == 202, profiled.text
    staged = roles.client("editor").post(f"{dw(roles)}/staging/generate")
    assert staged.status_code in (200, 201), staged.text
    fake_llm.calls.clear()
    fake_llm.script(answer({"staging": {"score": 80, "reason": "ok"}}))

    assert run(roles).status_code == 202

    seen = shown(fake_llm)
    assert seen["layers"]["staging"], "the staging tables over the seeded source are read"
    text = json.dumps(seen)
    for value in SENTINELS:
        assert value not in text, value


def test_the_ai_score_is_the_floor_of_the_scored_areas_average():
    assert ai_score([89, 90]) == (89, "B")
    assert ai_score([90, 90, 91]) == (90, "A")
    assert ai_score([70]) == (70, "C")
    assert ai_score([60, 59]) == (59, "F")
    assert ai_score([]) == (None, None)


def test_a_review_never_changes_the_checks_score(roles: RoleClients, model, warehouse, fake_llm):
    before = roles.client("viewer").get(f"{dw(roles)}/score").json()
    fake_llm.script(answer({"core": {"score": 5, "reason": "bad"}}, finding(severity="high")))

    assert run(roles).status_code == 202

    after = roles.client("viewer").get(f"{dw(roles)}/score").json()
    assert (after["score"], after["grade"], after["failed_checks"]) == (
        before["score"],
        before["grade"],
        before["failed_checks"],
    )


# -- starting it -------------------------------------------------------------------------


def test_a_viewer_may_read_but_not_run(roles: RoleClients, model, warehouse):
    refused = run(roles, "viewer")

    assert refused.status_code == 403
    assert listed(roles, "viewer")["items"] == []


def test_an_archived_workspace_refuses_to_run(roles: RoleClients, model, warehouse):
    roles.client("editor")  # makes the user a member
    assert archive(roles).status_code == 204

    refused = run(roles)

    assert (refused.status_code, code(refused)) == (409, "workspace_archived")


def test_without_an_agent_model_it_refuses_to_run(roles: RoleClients, warehouse):
    refused = run(roles)

    assert (refused.status_code, code(refused)) == (409, "no_agent_model")
    assert listed(roles)["has_agent_model"] is False


def test_before_set_up_it_is_not_found(roles: RoleClients, model):
    assert run(roles).status_code == 404
    assert roles.client("viewer").get(f"{dw(roles)}/evaluations").status_code == 404


def queued(roles: RoleClients) -> str:
    queue = QueuedJobRunner()
    queue.register(AI_REVIEW_JOB, lambda params, ctx: None)
    state = roles.app.state
    job = JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        roles.workspace_id,
        AI_REVIEW_JOB,
        {"workspace_id": str(roles.workspace_id)},
        title="AI review: Data Warehouse",
        created_by=roles.user("editor").id,
    )
    return str(job.id)


def test_a_review_already_going_is_refused_and_listed(roles: RoleClients, model, warehouse):
    job_id = queued(roles)

    refused = run(roles)

    assert (refused.status_code, code(refused)) == (409, "ai_review_running")
    page = listed(roles)
    assert page["running_job_id"] == job_id and page["has_agent_model"] is True


def test_a_failed_run_after_the_newest_review_is_listed(
    roles: RoleClients, model, warehouse, fake_llm, clock
):
    fake_llm.script(answer({"core": {"score": 80, "reason": "ok"}}))
    assert run(roles).status_code == 202
    clock.advance(timedelta(minutes=5))
    fake_llm.script(Reply(text="Sorry, I can't."))

    assert run(roles).status_code == 202

    page = listed(roles)
    assert len(page["items"]) == 1  # the review before it stays
    assert page["last_failure_at"] is not None
    assert page["last_failure_reason"] == "The AI's answer was not valid JSON."

    clock.advance(timedelta(minutes=5))
    fake_llm.script(answer({"core": {"score": 82, "reason": "ok"}}))
    assert run(roles).status_code == 202
    page = listed(roles)
    assert len(page["items"]) == 2 and page["last_failure_at"] is None


def test_a_blank_answer_fails_the_job_with_a_short_reason(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(Reply(text="  "))

    started = run(roles)

    job = roles.client("editor").get(f"/api/v1/jobs/{started.json()['job_id']}").json()
    assert job["status"] == "failed"
    page = listed(roles)
    assert page["items"] == []
    assert page["last_failure_reason"] == "The AI gave no answer."


# -- the Assistant -------------------------------------------------------------------------


def test_evaluate_dw_reports_a_review_already_going(roles: RoleClients, model, warehouse, fake_llm):
    job_id = queued(roles)

    status, seen = use(roles, fake_llm, "evaluate_dw", as_role="editor")

    assert status == "ok"
    reply = payload(seen)
    assert (reply["status"], reply["job_id"]) == ("already_running", job_id)


def test_evaluate_dw_starts_the_job(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(
        Reply(tool_calls=(tool("evaluate_dw"),)),
        answer({"core": {"score": 70, "reason": "ok"}}),  # the job, run inline
        Reply(text="Started."),
    )
    editor = roles.client("editor")

    events = ask(editor, roles, conversation(editor, roles), "Review my warehouse")

    [(_, started)] = [e for e in events if e[0] == "tool"]
    assert started["name"] == "evaluate_dw" and started["status"] == "ok"
    [review] = listed(roles)["items"]
    assert review["area_scores"]["core"]["score"] == 70


def test_a_viewer_is_not_offered_evaluate_dw(roles: RoleClients, model, warehouse, fake_llm):
    status, _ = use(roles, fake_llm, "evaluate_dw")

    assert status == "refused"


def test_get_ai_review_reads_the_latest_review(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(answer({"core": {"score": 70, "reason": "ok"}}, finding(severity="high")))
    assert run(roles).status_code == 202

    status, seen = use(roles, fake_llm, "get_ai_review")

    assert status == "ok"
    review = payload(seen)
    assert (review["score"], review["grade"]) == (70, "C")
    assert review["area_scores"] == {"core": {"score": 70, "reason": "ok"}}
    assert review["not_scored"] == ["kpis", "staging", "mart"]
    [read] = review["findings"]
    assert (read["index"], read["title"], read["category"]) == (
        0,
        "Grain is ambiguous",
        "Ambiguous grain",
    )


def test_an_ai_review_finding_page_offers_get_ai_review(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(Reply(text="hi"))
    viewer = roles.client("viewer")

    ask(
        viewer,
        roles,
        conversation(viewer, roles),
        "Explain this AI review finding and how to fix it: Grain",
        context={"type": "ai_review_finding", "id": "x:0", "label": "Grain"},
    )

    assert "get_ai_review" in {t.name for t in fake_llm.calls[0].tools}
