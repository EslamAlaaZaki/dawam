"""The AI review of the whole Data Warehouse (spec §6.11, story 122): Run AI review (and the
Assistant's ``evaluate_dw``) start an ``ai_review`` job: the agent model reads with tools and
submits a review; the server validates its area scores and findings and stores them as advice
that never touches the Checks score. The model is the scripted fake provider; jobs run
inline."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from dawam.modules.assistant import AI_REVIEW_JOB, ai_review
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.llm import Reply
from dawam.modules.warehouse import evaluation_service
from dawam.modules.warehouse.evaluation_service import ai_score
from tests.assistant import test_chat
from tests.assistant.test_chat import ask, conversation, tool, tool_names
from tests.assistant.test_source_tools import level, payload, use
from tests.kpis import test_kpi_links
from tests.kpis.test_kpi_links import column as kpi_column
from tests.kpis.test_kpi_links import put_links, put_mark
from tests.kpis.test_kpis import a_system, created
from tests.roles import RoleClients
from tests.sources import test_extraction
from tests.sources.test_pii_value_scan import SENTINELS, seeded_system
from tests.sources.test_profiling import profile_tables
from tests.warehouse.test_column_mappings import column, mapping_path, table
from tests.warehouse.test_mapping_branches import two_branches
from tests.workspaces.test_archive_delete import archive

model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # a Data Warehouse with Core and Mart tables (a fixture)
scratch_source = test_extraction.scratch_source  # a scratch source database (a fixture)


def dw(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse"


def submitted(area_scores: dict, *findings: dict) -> Reply:
    """The model's ``submit_ai_review`` call."""
    review = {"area_scores": area_scores, "findings": list(findings)}
    return Reply(tool_calls=(tool("submit_ai_review", "submit", **review),))


def answer(area_scores: dict, *findings: dict) -> tuple[Reply, Reply]:
    """A whole run: the model submits its review, then says it is done."""
    return submitted(area_scores, *findings), Reply(text="Reviewed.")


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


def version(roles: RoleClients, table_id: str) -> int:
    response = roles.client("viewer").get(f"{dw(roles)}/tables/{table_id}")
    assert response.status_code == 200, response.text
    return response.json()["version"]


def code(response) -> str:
    return response.json()["error"]["code"]


def shown(fake_llm) -> dict:
    """The starting overview the AI was shown (the JSON in the task's data block)."""
    call = next(c for c in fake_llm.calls if c.kind == "chat")
    text = next(m.content for m in call.messages if m.role == "user")
    opening = '<data source="starting overview">\n'
    return json.loads(text.split(opening, 1)[1].rsplit("\n</data>", 1)[0])


# -- the job -----------------------------------------------------------------------------


def test_the_job_stores_the_scores_and_findings_the_model_answered(
    roles: RoleClients, model, warehouse, fake_llm
):
    created(roles, name="Total loans", formula_text="sum of amount")
    created(roles, name="Loan count", source_system_id=a_system(roles))
    fake_llm.script(
        *answer(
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
    count, total = seen["kpis"]  # a Source System's KPIs are computed on the warehouse too
    assert (total["name"], total["formula_text"], total["formula_sql"]) == (
        "Total loans",
        "sum of amount",
        None,
    )
    assert (total["linked_measures"], total["cross_system"]) == ([], True)
    assert count["name"] == "Loan count" and "cross_system" not in count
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
    assert (review["tables_read"], review["kpis_read"], review["truncated"]) == (2, 2, False)
    assert review["created_by"]["user_id"] == str(roles.user("editor").id)
    assert review["created_by"]["display_name"]
    assert page["running_job_id"] is None and page["last_failure_at"] is None


def test_the_server_validates_what_the_model_answered(
    roles: RoleClients, model, warehouse, fake_llm
):
    long_category = "A very long category label the AI made up here"
    fake_llm.script(
        *answer(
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


def test_an_infinite_score_is_dropped():
    raw = {
        "core": {"score": float("inf"), "reason": "infinite"},
        "mart": {"score": float("nan"), "reason": "not a number"},
    }

    assert evaluation_service._area_scores(raw, {"core", "mart"}) == {}


def test_a_larger_data_warehouse_is_read_in_part_and_marked_truncated(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(evaluation_service, "MAX_REVIEW_TABLES", 1)
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))

    assert run(roles).status_code == 202

    seen = shown(fake_llm)
    assert seen["truncated"] is True
    assert sum(len(tables) for tables in seen["layers"].values()) == 1
    [review] = listed(roles)["items"]
    assert (review["tables_read"], review["truncated"]) == (1, True)


def test_the_starting_overview_never_carries_a_value_whatever_the_ai_settings(
    roles: RoleClients, model, warehouse, fake_llm, scratch_source
):
    level(roles, "samples")  # the overview is built by code: it shares no value even so
    system, tables = seeded_system(roles, scratch_source)
    profiled = profile_tables(
        roles, system, list(tables.values()), as_role="owner", keep_top_values=True
    )
    assert profiled.status_code == 202, profiled.text
    staged = roles.client("editor").post(f"{dw(roles)}/staging/generate")
    assert staged.status_code in (200, 201), staged.text
    fake_llm.calls.clear()
    fake_llm.script(*answer({"staging": {"score": 80, "reason": "ok"}}))

    assert run(roles).status_code == 202

    seen = shown(fake_llm)
    assert seen["layers"]["staging"], "the staging tables over the seeded source are read"
    [people] = [t for t in seen["layers"]["staging"] if t["source_table"].endswith(".people")]
    system_columns = {c["name"] for c in people["columns"] if c.get("system")}
    assert {"load_ts", "source_system"} <= system_columns
    text = json.dumps(seen)
    for value in SENTINELS:
        assert value not in text, value


def test_kpis_are_shown_with_their_definition_formula_sql_and_linked_measures(
    roles: RoleClients, model, warehouse, fake_llm
):
    total = created(
        roles,
        name="Total loans",
        definition="Asked for by jane.doe@example.com.",
        formula_text="sum of amount",
        formula_sql="SELECT SUM(amount) FROM fact_loan WHERE 'jane.doe@example.com' <> ''",
        unit="SAR per jane.doe@example.com",
    )
    linked = put_links(roles, total, [warehouse["amount"]["id"]])
    assert linked.status_code == 200, linked.text
    margin = created(roles, name="Margin")
    assert put_mark(roles, margin).status_code == 200
    fake_llm.script(*answer({"kpis": {"score": 70, "reason": "ok"}}))

    assert run(roles).status_code == 202

    kpis = {k["name"]: k for k in shown(fake_llm)["kpis"]}
    assert kpis["Total loans"]["definition"] == "Asked for by [redacted: email]."
    assert kpis["Total loans"]["formula_sql"] == (
        "SELECT SUM(amount) FROM fact_loan WHERE '[redacted: email]' <> ''"
    )
    assert kpis["Total loans"]["unit"] == "SAR per [redacted: email]"
    assert kpis["Total loans"]["linked_measures"] == ["core.fact_loan.amount"]
    assert kpis["Total loans"]["not_computable"] is None
    assert kpis["Margin"]["not_computable"] == "not_in_sources"


def test_columns_tables_and_mappings_are_shown_without_any_sql(
    roles: RoleClients, model, warehouse, fake_llm
):
    core, mart = warehouse["core"]["id"], warehouse["mart"]["id"]
    crm, cb = table(roles, "crm_customer", "core"), table(roles, "cb_customer", "core")
    kpi_column(
        roles,
        core,
        "customer_key",
        "fk",
        references_table_id=crm["id"],
        is_nullable=False,
        role_name="Borrower",
        description="Owner: jane.doe@example.com",
        semantic_type="identifier",
    )
    mapped = roles.client("editor").put(
        f"{mapping_path(roles, mart)}/columns/{warehouse['amount_m']['id']}",
        json={"mapping_type": "direct", "sql_expression": "fact_loan.amount"},
    )
    assert mapped.status_code == 200, mapped.text
    branched = {
        "mart": table(roles, "dim_customer", "mart"),
        "crm_id": column(roles, crm["id"], "customer_id"),
        "crm_name": column(roles, crm["id"], "full_name"),
        "cb_id": column(roles, cb["id"], "customer_id"),
        "cb_name": column(roles, cb["id"], "full_name"),
        "cb_email": column(roles, cb["id"], "email"),
    }
    for name in ("customer_id", "name", "email"):
        branched[{"customer_id": "key"}.get(name, name)] = column(
            roles, branched["mart"]["id"], name
        )
    two_branches(roles, branched)
    ruled = roles.client("editor").patch(
        mapping_path(roles, branched["mart"]["id"]),
        json={"version": 0, "integration_rule": "Ask ops@example.com which wins"},
    )
    assert ruled.status_code == 200, ruled.text
    regrained = roles.client("editor").patch(
        f"{dw(roles)}/tables/{core}",
        json={"grain": "One row per loan, ask ops@example.com", "version": version(roles, core)},
    )
    assert regrained.status_code == 200, regrained.text
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))

    assert run(roles).status_code == 202

    seen = shown(fake_llm)
    tables = {t["name"]: t for layer in seen["layers"].values() for t in layer}
    fact = tables["fact_loan"]
    assert (fact["is_aggregate"], fact["generated"], fact["unknown_member"]) == (
        False,
        False,
        False,
    )
    columns = {c["name"]: c for c in fact["columns"]}
    assert columns["amount"]["additivity"] == "additive"
    assert columns["amount"]["nullable"] is True
    key = columns["customer_key"]
    assert (key["nullable"], key["role_name"], key["semantic_type"]) == (
        False,
        "Borrower",
        "identifier",
    )
    assert key["description"] == "Owner: [redacted: email]"
    assert key["references"] == "core.crm_customer"
    assert "system" not in key and "pii" not in key
    assert tables["mart_loan"]["mapping"]["reads"] == ["fact_loan"]
    assert tables["mart_loan"]["mapping"]["columns"]["amount_m"] == "direct"
    assert fact["grain"] == "One row per loan, ask [redacted: email]"
    rule = tables["dim_customer"]["mapping"]["integration_rule"]
    assert rule == "Ask [redacted: email] which wins"
    branches = tables["dim_customer"]["mapping"]["branches"]
    assert [(b["name"], b["reads"]) for b in branches] == [
        ("CRM", ["crm_customer"]),
        ("Core Banking", ["cb_customer"]),
    ]
    assert branches[0]["columns"] == {
        "customer_id": "direct",
        "name": "direct",
        "email": "not_in_branch",
    }
    text = json.dumps(seen["layers"])
    assert "sql" not in text.lower()
    assert "fact_loan.amount" not in text and "crm_customer.customer_id" not in text


def test_the_checks_failing_now_are_shown(roles: RoleClients, model, warehouse, fake_llm):
    failing = roles.client("viewer").get(f"{dw(roles)}/score").json()["failed_checks"]
    assert failing, "the sample design fails some checks"
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))

    assert run(roles).status_code == 202

    assert shown(fake_llm)["failed_checks"] == [
        {"check": f["check_code"], "object": f["object_name"]} for f in failing
    ]


def test_a_payload_too_large_drops_mapping_detail_then_descriptions(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    described = roles.client("editor").patch(
        f"{dw(roles)}/tables/{warehouse['core']['id']}",
        json={"description": "Loans", "version": warehouse["core"]["version"]},
    )
    assert described.status_code == 200, described.text
    monkeypatch.setattr(ai_review, "MAX_PAYLOAD_BYTES", 10)
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))

    assert run(roles).status_code == 202

    seen = shown(fake_llm)
    assert seen["truncated"] is True
    for shown_table in [t for layer in seen["layers"].values() for t in layer]:
        assert "description" not in shown_table
        assert "columns" not in shown_table.get("mapping", {})
    [review] = listed(roles)["items"]
    assert review["truncated"] is True


def test_a_payload_still_too_large_shows_the_largest_tables_as_outlines(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_PAYLOAD_BYTES", 10)
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))

    job = job_of(roles, run(roles))

    tables = [t for layer in shown(fake_llm)["layers"].values() for t in layer]
    assert tables and all("columns" not in t for t in tables)
    fact = next(t for t in tables if t["name"] == "fact_loan")
    assert set(fact) == {"id", "name", "kind", "grain", "column_count"}
    assert fact["column_count"] >= 2
    assert "without their columns" in job["log"] and "over 10" in job["log"]


def test_a_run_at_the_tool_cap_can_still_submit(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_TOOL_CALLS", 2)
    read = Reply(tool_calls=(tool("get_object", "o", id=warehouse["core"]["id"]),))
    fake_llm.script(read, read, *answer(BOTH | {"core": {"score": 61, "reason": "ok"}}))

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert job["log"].count("get_object ok") == 2 and "submit_ai_review ok" in job["log"]
    assert "submit_ai_review" in tool_names(fake_llm, 2)  # offered after the cap
    assert tool_names(fake_llm, 2) == {"submit_ai_review"}
    [review] = listed(roles)["items"]
    assert review["area_scores"]["core"]["score"] == 61


def test_an_empty_submit_is_refused_and_may_be_sent_again(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(
        submitted({"gold": {"score": 70, "reason": "no such area"}}),
        *answer({"core": {"score": 72, "reason": "ok"}}),
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded"
    assert "submit_ai_review error: empty_review" in job["log"]
    [review] = listed(roles)["items"]
    assert review["area_scores"] == {"core": {"score": 72, "reason": "ok"}}


def test_an_unexpected_error_saving_fails_the_job_with_a_short_reason(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("connection reset by peer at 10.0.0.1")

    monkeypatch.setattr(evaluation_service.EvaluationService, "store", broken)
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))

    job = job_of(roles, run(roles))

    assert job["status"] == "failed"
    assert listed(roles)["last_failure_reason"] == "The review could not be saved."


def test_a_resumed_job_that_already_stored_its_review_never_stores_another(
    roles: RoleClients, model, warehouse, fake_llm, app
):
    from types import SimpleNamespace

    from dawam.modules.assistant.api import assistant_service

    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))
    started = run(roles)
    job_id = started.json()["job_id"]
    calls = len(fake_llm.calls)
    log: list[str] = []
    results: list[dict] = []
    ctx = SimpleNamespace(
        job_id=uuid.UUID(job_id),
        checkpoint=None,
        cancelled=False,
        log=log.append,
        progress=lambda value: None,
        save_checkpoint=lambda state: None,
        set_result=results.append,
    )
    params = {"workspace_id": str(roles.workspace_id), "user_id": str(roles.user("editor").id)}

    assistant_service(SimpleNamespace(app=app)).ai_review().run(params, ctx)

    assert len(fake_llm.calls) == calls  # the model is not asked again
    [review] = listed(roles)["items"]
    assert results == [{"review_id": review["id"], "findings": 0}]


def test_the_ai_score_is_the_floor_of_the_scored_areas_average():
    assert ai_score([89, 90]) == (89, "B")
    assert ai_score([90, 90, 91]) == (90, "A")
    assert ai_score([70]) == (70, "C")
    assert ai_score([60, 59]) == (59, "F")
    assert ai_score([]) == (None, None)


def test_a_review_never_changes_the_checks_score(roles: RoleClients, model, warehouse, fake_llm):
    before = roles.client("viewer").get(f"{dw(roles)}/score").json()
    fake_llm.script(*answer({"core": {"score": 5, "reason": "bad"}}, finding(severity="high")))

    assert run(roles).status_code == 202

    after = roles.client("viewer").get(f"{dw(roles)}/score").json()
    assert (after["score"], after["grade"], after["failed_checks"]) == (
        before["score"],
        before["grade"],
        before["failed_checks"],
    )


# -- the agent ---------------------------------------------------------------------------


BOTH = {"core": {"score": 70, "reason": "ok"}, "mart": {"score": 70, "reason": "ok"}}
"""Every area the ``warehouse`` fixture can score (it has Core and Mart tables)."""


def job_of(roles: RoleClients, started) -> dict:
    assert started.status_code == 202, started.text
    response = roles.client("editor").get(f"/api/v1/jobs/{started.json()['job_id']}")
    assert response.status_code == 200, response.text
    return response.json()


def test_the_agent_plans_reads_with_tools_then_submits(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(
        Reply(tool_calls=(tool("write_plan", "p", steps=["Read the overview", "Submit"]),)),
        Reply(tool_calls=(tool("get_object", "o", id=warehouse["core"]["id"]),)),
        *answer(BOTH | {"core": {"score": 66, "reason": "The grain is unclear."}}),
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job
    assert "write_plan ok" in job["log"] and "get_object ok" in job["log"]
    assert "submit_ai_review ok" in job["log"]
    # the AI never ticked its steps: submitting closes the plan
    assert [(step["text"], step["status"]) for step in job["plan"]] == [
        ("Read the overview", "done"),
        ("Submit", "done"),
    ]
    [review] = listed(roles)["items"]
    assert review["area_scores"]["core"] == {"score": 66, "reason": "The grain is unclear."}


def test_a_review_that_leaves_out_an_area_is_sent_back_once(
    roles: RoleClients, model, warehouse, fake_llm
):
    created(roles, name="Total loans")
    fake_llm.script(
        submitted(BOTH),
        *answer(BOTH | {"kpis": {"score": 55, "reason": "No Formula SQL."}}),
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert "submit_ai_review error: missing_area_scores" in job["log"]
    assert "submit_ai_review ok" in job["log"]
    [review] = listed(roles)["items"]
    assert set(review["area_scores"]) == {"kpis", "core", "mart"}
    assert review["score"] == 65  # floor((55 + 70 + 70) / 3)


def test_a_review_sent_again_keeps_the_scores_and_findings_sent_before(
    roles: RoleClients, model, warehouse, fake_llm
):
    created(roles, name="Total loans")
    fake_llm.script(
        submitted(BOTH, finding(title="Kept from the first")),
        *answer({"kpis": {"score": 55, "reason": "No Formula SQL."}, "core": "not a score"}),
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    [review] = listed(roles)["items"]
    assert {area: s["score"] for area, s in review["area_scores"].items()} == {
        "kpis": 55,
        "core": 70,
        "mart": 70,
    }
    assert [f["title"] for f in review["findings"]] == ["Kept from the first"]


def test_a_review_sent_back_is_kept_as_it_is_if_the_ai_does_not_send_it_again(
    roles: RoleClients, model, warehouse, fake_llm
):
    created(roles, name="Total loans")
    fake_llm.script(*answer(BOTH))

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert "submit_ai_review error: missing_area_scores" in job["log"]
    [review] = listed(roles)["items"]
    assert set(review["area_scores"]) == {"core", "mart"}


def test_a_review_sent_back_twice_is_saved_the_second_time(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(
        submitted({"core": {"score": 70, "reason": "first"}}),
        *answer({"core": {"score": 60, "reason": "second"}}),
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert job["log"].count("missing_area_scores") == 1 and "submit_ai_review ok" in job["log"]
    [review] = listed(roles)["items"]
    assert review["area_scores"] == {"core": {"score": 60, "reason": "second"}}


def test_a_run_that_never_submits_fails(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(Reply(text="Looks fine to me."))

    job = job_of(roles, run(roles))

    assert job["status"] == "failed"
    assert listed(roles)["items"] == []
    assert listed(roles)["last_failure_reason"] == "The AI finished without submitting a review."


def test_a_second_submit_is_refused(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(
        submitted(BOTH | {"core": {"score": 70, "reason": "first"}}),
        submitted(BOTH | {"core": {"score": 10, "reason": "second"}}),
        Reply(text="Reviewed."),
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded"
    assert "submit_ai_review refused" in job["log"]
    [review] = listed(roles)["items"]
    assert review["area_scores"]["core"]["reason"] == "first"


FORBIDDEN = {
    "run_source_query",
    "query_file",
    "get_pii_findings",
    "get_snapshot_diff",
    "get_ai_review",
    "ask_member",
    "find_tools",
    "start_job",
    "evaluate_dw",
    "generate_dw_schema",
    "suggest_kpis",
}


def test_the_agent_gets_exactly_the_read_only_review_tools(
    roles: RoleClients, model, warehouse, fake_llm
):
    assert {
        "workspace_overview",
        "get_schema",
        "get_object",
        "compare_objects",
        "search_workspace",
        "find_columns",
        "render_diagram",
        "list_kpis",
        "run_validation",
        "get_checks",
        "get_kpi_coverage",
        "explain_check",
        "get_relationships",
        "get_profile",
        "search_documents",
        "list_files",
        "read_file",
        "describe_image",
        "web_search",
        "web_fetch",
        "write_plan",
        "update_plan",
    } == ai_review.REVIEW_TOOLS
    level(roles, "samples")
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}))

    assert run(roles).status_code == 202

    offered = tool_names(fake_llm)
    assert "submit_ai_review" in offered and "get_profile" in offered
    assert offered <= ai_review.REVIEW_TOOLS | {"submit_ai_review"}
    assert not offered & FORBIDDEN


def test_without_shared_profiles_the_agent_may_not_read_profiles(
    roles: RoleClients, model, warehouse, fake_llm
):
    level(roles, "metadata")
    fake_llm.script(
        Reply(tool_calls=(tool("get_profile", "g", table_ids=[warehouse["core"]["id"]]),)),
        *answer({"core": {"score": 70, "reason": "ok"}}),
    )

    job = job_of(roles, run(roles))

    assert "get_profile" not in tool_names(fake_llm)
    assert "get_profile refused" in job["log"]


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
    fake_llm.script(*answer({"core": {"score": 80, "reason": "ok"}}))
    assert run(roles).status_code == 202
    clock.advance(timedelta(minutes=5))
    fake_llm.script(Reply(text="Sorry, I can't."))

    assert run(roles).status_code == 202

    page = listed(roles)
    assert len(page["items"]) == 1  # the review before it stays
    assert page["last_failure_at"] is not None
    assert page["last_failure_reason"] == "The AI finished without submitting a review."

    clock.advance(timedelta(minutes=5))
    fake_llm.script(*answer({"core": {"score": 82, "reason": "ok"}}))
    assert run(roles).status_code == 202
    page = listed(roles)
    assert len(page["items"]) == 2 and page["last_failure_at"] is None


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
        *answer({"core": {"score": 70, "reason": "ok"}}),  # the job, run inline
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


def test_get_kpi_coverage_gives_each_kpis_state(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    from dawam.modules.assistant.internal import tools as assistant_tools

    monkeypatch.setattr(assistant_tools, "MAX_PAGE_SIZE", 1)  # names from every page
    linked = created(roles, name="Total loans")
    assert put_links(roles, linked, [warehouse["amount"]["id"]]).status_code == 200
    margin = created(roles, name="Margin")
    assert put_mark(roles, margin, "No cost data; ask ops@example.com").status_code == 200
    created(roles, name="Bare")

    status, seen = use(roles, fake_llm, "get_kpi_coverage")
    _, only = use(roles, fake_llm, "get_kpi_coverage", state="not_linked")

    assert status == "ok"
    coverage = payload(seen)
    states = {k["name"]: (k["state"], k["source_system_id"]) for k in coverage["kpis"]}
    assert states == {
        "Total loans": ("needs_mapping", None),
        "Margin": ("not_in_sources", None),
        "Bare": ("not_linked", None),
    }
    reasons = {k["name"]: k.get("marked_reason") for k in coverage["kpis"]}
    assert reasons["Margin"] == "No cost data; ask [redacted: email]"
    assert reasons["Bare"] is None
    assert coverage["counts"] == {"needs_mapping": 1, "not_in_sources": 1, "not_linked": 1}
    assert [k["name"] for k in payload(only)["kpis"]] == ["Bare"]


def test_get_ai_review_reads_the_latest_review(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(*answer({"core": {"score": 70, "reason": "ok"}}, finding(severity="high")))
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
