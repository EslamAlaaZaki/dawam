"""The AI review of the whole Data Warehouse (spec §6.11, story 122): Run AI review (and the
Assistant's ``evaluate_dw``) start an ``ai_review`` job that works through passes the code
builds (every table and KPI in passes sized by their data, run a few at a time, then one
pass per area), re-checks the previous
review's findings, merges duplicates, files each finding under a fixed category and stores
the review scored by rule, as advice that never touches the Checks score. The model is the
scripted fake provider; jobs run inline.

The ``warehouse`` fixture has one Core and one Mart table, so a run without KPIs has four
passes, in order: Core tables, Mart tables, Core area, Mart area. Passes run one at a time
here (``in_order``), so the scripted replies meet them in that order; the parallel run has
its own test."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from dawam.modules.assistant import AI_REVIEW_JOB, ai_review
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.llm import LlmError, Reply
from dawam.modules.llm.gateway import RATE_LIMIT
from dawam.modules.warehouse import evaluation_service
from tests.assistant import test_chat
from tests.assistant.test_ai_call_features import usage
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

PARALLEL_PASSES = ai_review.PARALLEL_PASSES  # before ``in_order`` changes it
model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # a Data Warehouse with Core and Mart tables (a fixture)
scratch_source = test_extraction.scratch_source  # a scratch source database (a fixture)


@pytest.fixture(autouse=True)
def in_order(monkeypatch):
    """One pass at a time, so the scripted replies meet the passes in their order."""
    monkeypatch.setattr(ai_review, "PARALLEL_PASSES", 1)


def dw(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse"


def submitted(*findings: dict, verdicts: list[dict] | None = None) -> Reply:
    """A pass's ``submit_ai_review`` call."""
    answer: dict = {"findings": list(findings)}
    if verdicts is not None:
        answer["verdicts"] = verdicts
    return Reply(tool_calls=(tool("submit_ai_review", "submit", **answer),))


CLEAN = submitted()
"""A pass with nothing to report."""
FOUR_CLEAN = (CLEAN, CLEAN, CLEAN, CLEAN)


def answered(value: dict) -> Reply:
    """The JSON answer of the merge or the classification call."""
    return Reply(text=json.dumps(value))


def filed(*categories: str) -> Reply:
    return answered({"categories": [{"index": i, "category": c} for i, c in enumerate(categories)]})


NO_DUPLICATES = answered({"duplicates": []})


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


def job_of(roles: RoleClients, started) -> dict:
    assert started.status_code == 202, started.text
    response = roles.client("editor").get(f"/api/v1/jobs/{started.json()['job_id']}")
    assert response.status_code == 200, response.text
    return response.json()


OPENING = '<data source="review pass">\n'


def passes(fake_llm) -> dict[str, dict]:
    """Each pass's data as the AI was shown it, by the pass's title (its first call)."""
    seen: dict[str, dict] = {}
    for call in fake_llm.calls:
        text = next((m.content for m in call.messages if m.role == "user"), "")
        if call.kind == "chat" and OPENING in text:
            title = text.split(".", 1)[0]
            data = text.split(OPENING, 1)[1].rsplit("\n</data>", 1)[0]
            seen.setdefault(title, json.loads(data))
    return seen


def tables_of(data: dict) -> list[dict]:
    return [t for tables in data.get("layers", {}).values() for t in tables]


# -- coverage, by code -------------------------------------------------------------------


def test_every_table_and_every_kpi_lands_in_exactly_one_batch(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_PASS_ITEMS", 2)
    table(roles, "dim_branch", "core")
    table(roles, "dim_product", "core")
    for name in ("Total loans", "Loan count", "Average rate"):
        created(roles, name=name)
    # Core 1/2, Core 2/2, Mart 1/1, KPIs 1/2, KPIs 2/2, KPIs area, Core area, Mart area
    fake_llm.script(*[CLEAN] * 8)

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    seen = passes(fake_llm)
    assert list(seen) == [
        "Core tables 1/2",
        "Core tables 2/2",
        "Mart tables 1/1",
        "KPIs 1/2",
        "KPIs 2/2",
        "KPIs area 1/3",
        "Core area 2/3",
        "Mart area 3/3",
    ]
    batched = [
        t["name"] for title, data in seen.items() if "tables" in title for t in tables_of(data)
    ]
    assert sorted(batched) == ["dim_branch", "dim_product", "fact_loan", "mart_loan"]
    kpis = [
        k["name"]
        for title, data in seen.items()
        if title.startswith("KPIs ") and "area" not in title
        for k in data["kpis"]
    ]
    assert sorted(kpis) == ["Average rate", "Loan count", "Total loans"]
    assert "Reviewed 4 of 4 tables, 3 of 3 KPIs." in job["log"]
    assert [(s["text"], s["status"]) for s in job["plan"]] == [
        ("Core tables 2/2", "done"),
        ("Mart tables 1/1", "done"),
        ("KPIs 2/2", "done"),
        ("Areas 3/3", "done"),
        ("Merge duplicate findings", "done"),
        ("File findings by category", "done"),
    ]


def test_kpis_past_one_page_each_land_in_exactly_one_batch(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_PAGE_SIZE", 2)
    monkeypatch.setattr(ai_review, "MAX_PASS_ITEMS", 2)
    names = ["K1", "K2", "K3", "K4", "K5"]
    for name in names:
        created(roles, name=name)
    fake_llm.script(*[CLEAN] * 8)  # Core, Mart, KPIs 1/3 to 3/3, the three areas

    job = job_of(roles, run(roles))

    seen = passes(fake_llm)
    batched = [
        k["name"]
        for t, d in seen.items()
        if t.startswith("KPIs ") and "area" not in t
        for k in d["kpis"]
    ]
    assert sorted(batched) == names
    assert "Reviewed 2 of 2 tables, 5 of 5 KPIs." in job["log"]
    [review] = listed(roles)["items"]
    assert (review["kpis_read"], review["truncated"]) == (5, False)


def test_passes_are_filled_by_data_so_many_small_kpis_need_few_passes(
    roles: RoleClients, model, warehouse, fake_llm
):
    names = [f"K{i:02}" for i in range(12)]
    for name in names:
        created(roles, name=name)
    fake_llm.script(*[CLEAN] * 6)  # Core, Mart, KPIs 1/2, KPIs 2/2, the three areas

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    seen = passes(fake_llm)
    kpi_passes = [t for t in seen if t.startswith("KPIs ") and "area" not in t]
    assert kpi_passes == ["KPIs 1/2", "KPIs 2/2"]  # at most MAX_PASS_ITEMS each; 3 at 5 each
    assert [len(seen[t]["kpis"]) for t in kpi_passes] == [ai_review.MAX_PASS_ITEMS, 2]


def test_a_pass_holds_what_fits_its_data_budget_and_a_larger_item_goes_alone(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "PASS_BUDGET_BYTES", 10)
    table(roles, "dim_branch", "core")
    fake_llm.script(*[CLEAN] * 5)  # Core 1/2, Core 2/2, Mart 1/1, Core area, Mart area

    job = job_of(roles, run(roles))

    seen = passes(fake_llm)
    assert [len(tables_of(seen[t])) for t in ("Core tables 1/2", "Core tables 2/2")] == [1, 1]
    assert "Reviewed 3 of 3 tables, 0 of 0 KPIs." in job["log"]


def test_passes_run_three_at_a_time_and_a_rate_limited_one_is_tried_again(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    assert PARALLEL_PASSES == 3
    monkeypatch.setattr(ai_review, "PARALLEL_PASSES", 3)
    created(roles, name="Total loans")  # Core, Mart and KPIs passes, then three areas
    together = threading.Barrier(3, timeout=10)
    started: list[str] = []
    real = ai_review.run_agent

    def watched(gateway, tools, *, history, **kwargs):
        title = history[0].content.split(".", 1)[0]
        first = title not in started
        started.append(title)
        if first and "area" not in title:
            together.wait()  # all three table and KPI passes are running at once
        if first and title == "Mart tables 1/1":
            raise LlmError(RATE_LIMIT, "Too many requests.")
        return real(gateway, tools, history=history, **kwargs)

    monkeypatch.setattr(ai_review, "run_agent", watched)
    fake_llm.script(*[CLEAN] * 6)

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert job["log"].count("did not finish: trying it once more.") == 1
    assert "Mart tables 1/1 did not finish: trying it once more." in job["log"]
    assert started.index("Mart tables 1/1") < started.index("Core area 2/3")  # areas last
    assert {u for u in usage(roles.app)} == {("ai_review", uuid.UUID(job["id"]))}  # every thread
    assert "Reviewed 2 of 2 tables, 1 of 1 KPIs." in job["log"]
    assert [(s["text"], s["status"]) for s in job["plan"]] == [
        ("Core tables 1/1", "done"),
        ("Mart tables 1/1", "done"),
        ("KPIs 1/1", "done"),
        ("Areas 3/3", "done"),
        ("Merge duplicate findings", "done"),
        ("File findings by category", "done"),
    ]


def test_model_failures_from_overlapping_passes_add_up():
    a = {"model_id": "a", "code": "rate_limit", "message": "busy"}
    b = {"model_id": "b", "code": "unavailable", "message": "down"}

    first = ai_review._merged_models(None, {"serving": "b", "failed": [a]})
    both = ai_review._merged_models(first, {"serving": "c", "failed": [b]})

    assert first == {"serving": "b", "failed": [a]}
    assert both == {"serving": "c", "failed": [a, b]}
    assert ai_review._merged_models(both, {"serving": "a", "failed": []})["serving"] == "c"


def test_a_resumed_job_runs_only_the_passes_not_finished(
    roles: RoleClients, model, warehouse, fake_llm, app
):
    from dawam.modules.assistant.api import assistant_service

    saved: list[dict] = []
    lines: list[str] = []
    ctx = SimpleNamespace(
        job_id=uuid.UUID(queued(roles)),
        checkpoint={
            "done": {"core:1": {"findings": [finding(title="Found before")], "verdicts": []}},
            "running": {"mart:1": {"tries": 2, "run": None}},
        },
        cancelled=False,
        log=lines.append,
        progress=lambda value: None,
        save_checkpoint=saved.append,
        set_result=lambda result: None,
    )
    params = {"workspace_id": str(roles.workspace_id), "user_id": str(roles.user("editor").id)}
    fake_llm.script(Reply(text="Sorry."), CLEAN, CLEAN)  # Mart's last try, the two areas

    assistant_service(SimpleNamespace(app=app)).ai_review().run(params, ctx)

    assert list(passes(fake_llm)) == ["Mart tables 1/1", "Core area 1/2", "Mart area 2/2"]
    assert "Resumed after 1 of 4 passes." in lines
    assert "Mart tables 1/1 failed twice: not reviewed: mart.mart_loan." in lines
    last = saved[-1]
    assert set(last["done"]) == {"core:1", "mart:1", "area:core", "area:mart"}
    assert last["done"]["mart:1"] == {"failed": True} and last["running"] == {}
    area = passes(fake_llm)["Core area 1/2"]
    assert area["filed_findings"] == [{"title": "Found before"}]
    [review] = listed(roles)["items"]
    assert [f["title"] for f in review["findings"]] == ["Found before"]


def test_a_pass_that_fails_once_is_tried_again(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(Reply(text="Looks fine."), submitted(finding()), CLEAN, CLEAN, CLEAN)

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert "Core tables 1/1 did not finish: trying it once more." in job["log"]
    [review] = listed(roles)["items"]
    assert [f["title"] for f in review["findings"]] == ["Grain is ambiguous"]


def test_a_batch_that_fails_twice_is_named_in_the_log_and_the_area_reason_and_still_saves(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(Reply(text="Sorry."), LlmError("bad_request", "down"), CLEAN, CLEAN, CLEAN)

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert "Core tables 1/1 failed twice: not reviewed: core.fact_loan." in job["log"]
    assert ("Core tables 1/1", "failed") in [(s["text"], s["status"]) for s in job["plan"]]
    assert "Reviewed 1 of 2 tables, 0 of 0 KPIs." in job["log"]
    [review] = listed(roles)["items"]
    assert review["area_scores"]["core"] == {
        "score": 100,
        "reason": "No findings. Not reviewed: core.fact_loan.",
    }


def test_a_run_where_no_pass_submits_fails(roles: RoleClients, model, warehouse, fake_llm):
    fake_llm.script(*[Reply(text="Looks fine to me.")] * 8)

    job = job_of(roles, run(roles))

    assert job["status"] == "failed"
    assert listed(roles)["items"] == []
    assert listed(roles)["last_failure_reason"] == "The AI finished without submitting a review."


# -- what each pass reads ----------------------------------------------------------------


def test_kpis_come_with_their_formula_sql_linked_measures_and_column_types(
    roles: RoleClients, model, warehouse, fake_llm
):
    total = created(
        roles,
        name="Total loans",
        definition="Asked for by jane.doe@example.com.",
        formula_text="sum of amount",
        formula_sql="SELECT SUM(f.amount) FROM fact_loan f WHERE 'jane.doe@example.com' <> ''",
        unit="SAR per jane.doe@example.com",
    )
    linked = put_links(roles, total, [warehouse["amount"]["id"]])
    assert linked.status_code == 200, linked.text
    margin = created(roles, name="Margin", source_system_id=a_system(roles))
    assert put_mark(roles, margin).status_code == 200
    fake_llm.script(*[CLEAN] * 6)  # Core, Mart, KPIs, then the three areas

    assert run(roles).status_code == 202

    data = passes(fake_llm)["KPIs 1/1"]
    assert data["platform"] == "postgresql"
    kpis = {k["name"]: k for k in data["kpis"]}
    assert kpis["Total loans"]["definition"] == "Asked for by [redacted: email]."
    assert kpis["Total loans"]["formula_sql"] == (
        "SELECT SUM(f.amount) FROM fact_loan f WHERE '[redacted: email]' <> ''"
    )
    assert kpis["Total loans"]["unit"] == "SAR per [redacted: email]"
    assert kpis["Total loans"]["linked_measures"] == ["core.fact_loan.amount"]
    assert list(kpis["Total loans"]["column_types"]) == ["fact_loan.amount"]
    assert kpis["Total loans"]["cross_system"] is True
    assert kpis["Margin"]["not_computable"] == "not_in_sources"
    assert "cross_system" not in kpis["Margin"]
    # the KPI area pass, which re-checks the previous KPI findings, has what they rest on
    area = passes(fake_llm)["KPIs area 1/3"]
    assert area["platform"] == "postgresql"
    rechecked = {k["name"]: k for k in area["kpis"]}["Total loans"]
    assert rechecked["formula_sql"] == kpis["Total loans"]["formula_sql"]
    assert rechecked["column_types"] == kpis["Total loans"]["column_types"]


def test_every_pass_names_the_target_platform_and_says_its_items_are_included(
    roles: RoleClients, model, warehouse, fake_llm
):
    created(roles, name="Total loans")
    fake_llm.script(
        CLEAN,
        submitted(finding(title="Mart misses a measure", area="mart")),
        CLEAN,
        CLEAN,
        CLEAN,
        CLEAN,
    )

    assert run(roles).status_code == 202

    tasks = {}
    for call in fake_llm.calls:
        text = next((m.content for m in call.messages if m.role == "user"), "")
        if call.kind == "chat" and OPENING in text:
            tasks.setdefault(text.split(".", 1)[0], text.split(OPENING, 1)[0])
    assert list(tasks) == [
        "Core tables 1/1",
        "Mart tables 1/1",
        "KPIs 1/1",
        "KPIs area 1/3",
        "Core area 2/3",
        "Mart area 3/3",
    ]
    for title, task in tasks.items():
        assert "Target platform: postgresql" in task, title
    assert "Its 1 tables are included below in full" in tasks["Core tables 1/1"]
    assert "Its 1 KPIs are included below in full" in tasks["KPIs 1/1"]
    assert "included below in outline" in tasks["Core area 2/3"]
    seen = passes(fake_llm)
    assert all(data["platform"] == "postgresql" for data in seen.values())
    # an area pass gets what its area's table passes filed, to report only what crosses tables
    assert seen["Mart area 3/3"]["filed_findings"] == [{"title": "Mart misses a measure"}]
    assert "filed_findings" not in seen["Core area 2/3"]
    system = fake_llm.calls[0].messages[0].content
    assert "filed_findings" in system and "target platform" in system


def test_a_table_pass_shows_columns_keys_and_mappings_with_their_sql_redacted(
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
    fake_llm.script(*FOUR_CLEAN)

    assert run(roles).status_code == 202

    seen = passes(fake_llm)
    tables = {
        t["name"]: t for title, data in seen.items() if "tables" in title for t in tables_of(data)
    }
    fact = tables["fact_loan"]
    assert (fact["is_aggregate"], fact["generated"], fact["unknown_member"]) == (
        False,
        False,
        False,
    )
    columns = {c["name"]: c for c in fact["columns"]}
    assert columns["amount"]["additivity"] == "additive"
    key = columns["customer_key"]
    assert (key["nullable"], key["role_name"], key["semantic_type"]) == (
        False,
        "Borrower",
        "identifier",
    )
    assert key["description"] == "Owner: [redacted: email]"
    assert key["references"] == "core.crm_customer"
    assert fact["grain"] == "One row per loan, ask [redacted: email]"
    loan = tables["mart_loan"]["mapping"]
    assert (loan["reads"], loan["columns"]["amount_m"]) == (["fact_loan"], "direct")
    assert loan["sql"]["amount_m"] == "fact_loan.amount"
    customer = tables["dim_customer"]["mapping"]
    assert customer["integration_rule"] == "Ask [redacted: email] which wins"
    assert [(b["name"], b["reads"]) for b in customer["branches"]] == [
        ("CRM", ["crm_customer"]),
        ("Core Banking", ["cb_customer"]),
    ]
    assert customer["branches"][0]["columns"]["email"] == "not_in_branch"
    assert customer["branches"][0]["from"]
    # the area pass sees the Mart beside Core, in outline
    area = seen["Mart area 2/2"]["layers"]
    assert {t["name"] for t in area["core"]} >= {"fact_loan", "crm_customer"}
    assert next(t for t in area["mart"] if t["name"] == "mart_loan")["reads"] == ["fact_loan"]


def test_no_pass_carries_a_sampled_value_whatever_the_ai_settings(
    roles: RoleClients, model, warehouse, fake_llm, scratch_source
):
    level(roles, "samples")  # the data is built by code: it shares no value even so
    system, tables = seeded_system(roles, scratch_source)
    profiled = profile_tables(
        roles, system, list(tables.values()), as_role="owner", keep_top_values=True
    )
    assert profiled.status_code == 202, profiled.text
    staged = roles.client("editor").post(f"{dw(roles)}/staging/generate")
    assert staged.status_code in (200, 201), staged.text
    fake_llm.calls.clear()
    fake_llm.script(*[CLEAN] * 20)  # more than enough

    assert run(roles).status_code == 202

    seen = passes(fake_llm)
    staging = [
        t for title, d in seen.items() if title.startswith("Staging tables") for t in tables_of(d)
    ]
    assert staging, "the staging tables over the seeded source are read"
    [people] = [t for t in staging if t["source_table"].endswith(".people")]
    assert {"load_ts", "source_system"} <= {c["name"] for c in people["columns"] if c.get("system")}
    text = json.dumps(seen)
    for value in SENTINELS:
        assert value not in text, value


def test_every_failing_check_reaches_exactly_one_pass(
    roles: RoleClients, model, warehouse, fake_llm
):
    failing = roles.client("viewer").get(f"{dw(roles)}/score").json()["failed_checks"]
    assert failing, "the sample design fails some checks"
    fake_llm.script(*FOUR_CLEAN)

    assert run(roles).status_code == 202

    shown = [
        (c["check"], c["object"])
        for data in passes(fake_llm).values()
        for c in data["failed_checks"]
    ]
    assert sorted(shown) == sorted((f["check_code"], f["object_name"]) for f in failing)


def test_a_pass_too_large_drops_detail_then_shows_outlines(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_PAYLOAD_BYTES", 10)
    fake_llm.script(*FOUR_CLEAN)

    job = job_of(roles, run(roles))

    data = passes(fake_llm)["Core tables 1/1"]
    assert data["truncated"] is True
    [fact] = tables_of(data)
    assert set(fact) == {"id", "name", "kind", "grain", "column_count"}
    assert "Core tables 1/1: it shows 1 of the largest tables without their columns." in job["log"]
    [review] = listed(roles)["items"]
    assert review["truncated"] is True


def test_a_shortened_pass_cuts_its_own_copy_and_says_so(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_PAYLOAD_BYTES", 10)
    created(roles, name="Total loans", formula_sql="SELECT SUM(f.amount) FROM fact_loan f")
    fake_llm.script(*[CLEAN] * 6)  # Core, Mart, KPIs, the three areas

    job = job_of(roles, run(roles))

    seen = passes(fake_llm)
    assert set(tables_of(seen["Core tables 1/1"])[0]) == {
        "id",
        "name",
        "kind",
        "grain",
        "column_count",
    }
    # the KPI read after the cut Core pass still sees fact_loan's columns
    [kpi] = seen["KPIs 1/1"]["kpis"]
    assert list(kpi["column_types"]) == ["fact_loan.amount"]
    # the KPI area keeps names and measures, without Formula SQL, and says it is shortened
    area = seen["KPIs area 1/3"]
    assert area["truncated"] is True and area["kpis"][0]["name"] == "Total loans"
    assert "formula_sql" not in area["kpis"][0]
    assert "KPIs area 1/3: too large: it leaves out the KPIs' Formula SQL." in job["log"]
    task = next(
        m.content
        for c in fake_llm.calls
        for m in c.messages
        if m.role == "user" and m.content.startswith("Core tables 1/1.")
    )
    assert "shortened to fit" in task and "in full" not in task


def test_every_table_is_read_however_many_there_are(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_PASS_ITEMS", 1)
    assert not hasattr(evaluation_service, "MAX_REVIEW_TABLES")  # batching needs no cap
    for i in range(3):
        table(roles, f"dim_extra_{i}", "core")
    fake_llm.script(*[CLEAN] * 7)  # Core 1/4 to 4/4, Mart 1/1, Core area, Mart area

    job = job_of(roles, run(roles))

    assert "Reviewed 5 of 5 tables, 0 of 0 KPIs." in job["log"]
    [review] = listed(roles)["items"]
    assert (review["tables_read"], review["truncated"]) == (5, False)


def test_the_score_counts_findings_past_the_storage_cap(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(evaluation_service, "MAX_FINDINGS", 1)
    fake_llm.script(
        submitted(
            finding(title="High", severity="high"),
            finding(title="Low", severity="low"),
            finding(title="Invalid", severity="critical"),
        ),
        CLEAN,
        CLEAN,
        CLEAN,
        NO_DUPLICATES,
        filed("Grain and additivity", "Coverage", "Other"),
    )

    job = job_of(roles, run(roles))

    [review] = listed(roles)["items"]
    assert [f["title"] for f in review["findings"]] == ["High"]
    assert review["area_scores"]["core"] == {
        "score": 95,  # 100 - 4.5 - 0.5625, rounded
        "reason": "Lost 4.5 on Grain and additivity (1 high), 0.5625 on Coverage (1 low).",
    }
    assert (
        "Stored the first 1 of 2 findings, high severity first; the score counts them all."
        in (job["log"])
    )


def test_a_pass_at_the_tool_cap_can_still_submit(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    monkeypatch.setattr(ai_review, "MAX_TOOL_CALLS", 2)
    read = Reply(tool_calls=(tool("get_object", "o", id=warehouse["core"]["id"]),))
    fake_llm.script(read, read, *FOUR_CLEAN)

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    assert job["log"].count("get_object ok") == 2
    assert tool_names(fake_llm, 2) == {"submit_ai_review"}  # offered after the cap


# -- re-verification ----------------------------------------------------------------------


def test_previous_findings_are_re_checked_still_open_kept_the_rest_dropped(
    roles: RoleClients, model, warehouse, fake_llm, clock
):
    first = [finding(title=t, severity="high") for t in ("Kept one", "Fixed one", "Wrong one")]
    fake_llm.script(CLEAN, CLEAN, submitted(*first), CLEAN, NO_DUPLICATES)
    assert run(roles).status_code == 202
    [before] = listed(roles)["items"]
    assert before["score"] < 100
    clock.advance(timedelta(minutes=5))  # the second review is the newer
    fake_llm.calls.clear()
    verdicts = [
        {"index": 0, "status": "still_open", "evidence": "The grain is still unclear."},
        {"index": 1, "status": "fixed", "evidence": "The grain now says one row per loan."},
        {"index": 2, "status": "was_wrong", "evidence": "The table is a dimension."},
    ]
    fake_llm.script(CLEAN, CLEAN, submitted(verdicts=verdicts), CLEAN)

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    shown = passes(fake_llm)["Core area 1/2"]["previous_findings"]
    assert [(p["index"], p["title"], p["area"]) for p in shown] == [
        (0, "Kept one", "core"),
        (1, "Fixed one", "core"),
        (2, "Wrong one", "core"),
    ]
    assert all(set(p) <= {"index", "title", "area", "table", "detail"} for p in shown)
    sent = json.dumps([m.content for c in fake_llm.calls for m in c.messages])
    assert "area_scores" not in sent and before["area_scores"]["core"]["reason"] not in sent
    assert 'Previous finding "Kept one": still open. The grain is still unclear.' in job["log"]
    assert 'Previous finding "Fixed one": fixed. The grain now says one row per loan.' in job["log"]
    assert 'Previous finding "Wrong one": was wrong. The table is a dimension.' in job["log"]
    [after, _] = listed(roles)["items"]
    assert [f["title"] for f in after["findings"]] == ["Kept one"]
    assert after["findings"][0]["severity"] == "high"


def test_a_previous_finding_the_pass_shows_no_evidence_for_is_not_confirmed_and_dropped(
    roles: RoleClients, model, warehouse, fake_llm, clock
):
    first = [finding(title=t, severity="high") for t in ("Unseen one", "Bare one")]
    fake_llm.script(CLEAN, CLEAN, submitted(*first), CLEAN, NO_DUPLICATES)
    assert run(roles).status_code == 202
    clock.advance(timedelta(minutes=5))  # the second review is the newer
    verdicts = [
        {"index": 0, "status": "not_confirmed", "evidence": "The SQL is not in this pass."},
        {"index": 1, "status": "still_open", "evidence": "  "},  # no evidence: not confirmed
    ]
    fake_llm.script(CLEAN, CLEAN, submitted(verdicts=verdicts), CLEAN)

    job = job_of(roles, run(roles))

    assert (
        'Previous finding "Unseen one": not confirmed. The SQL is not in this pass.' in (job["log"])
    )
    assert 'Previous finding "Bare one": not confirmed.' in job["log"]
    [after, _] = listed(roles)["items"]
    assert after["findings"] == [] and after["area_scores"]["core"]["score"] == 100


def test_a_previous_finding_without_a_verdict_is_kept_and_logged(
    roles: RoleClients, model, warehouse, fake_llm, clock
):
    fake_llm.script(CLEAN, CLEAN, submitted(finding(title="Old one")), CLEAN)
    assert run(roles).status_code == 202
    clock.advance(timedelta(minutes=5))  # the second review is the newer
    fake_llm.script(*FOUR_CLEAN)

    job = job_of(roles, run(roles))

    assert (
        'Previous finding "Old one": not re-checked (no verdict), kept as still open.'
        in (job["log"])
    )
    assert [f["title"] for f in listed(roles)["items"][0]["findings"]] == ["Old one"]


# -- dismissing ----------------------------------------------------------------------------

REASON = "Oracle stores booleans as NUMBER(1), so = 1 is right."


def dismiss(roles: RoleClients, review: dict, finding_id: str, role="editor", **body):
    return roles.client(role).post(
        f"{dw(roles)}/evaluations/{review['id']}/findings/{finding_id}/dismiss", json=body
    )


def restore(roles: RoleClients, review: dict, finding_id: str, role="editor"):
    return roles.client(role).post(
        f"{dw(roles)}/evaluations/{review['id']}/findings/{finding_id}/restore"
    )


def one_high_finding(roles: RoleClients, fake_llm, title="Wrong one") -> dict:
    """A review whose one finding (high, Grain and additivity, Core) costs Core 4.5."""
    fake_llm.script(
        submitted(finding(title=title, severity="high")),
        CLEAN,
        CLEAN,
        CLEAN,
        filed("Grain and additivity"),
    )
    assert run(roles).status_code == 202
    return listed(roles)["items"][0]


def test_dismiss_and_restore_recalculate_the_area_scores_and_the_total(
    roles: RoleClients, model, warehouse, fake_llm
):
    review = one_high_finding(roles, fake_llm)
    assert (review["score"], review["score_with_dismissed"]) == (98, None)
    [wrong] = review["findings"]
    assert wrong["dismissed"] is None

    response = dismiss(roles, review, wrong["id"], reason=f"  {REASON} ")

    assert response.status_code == 200, response.text
    after = response.json()
    assert after["area_scores"]["core"] == {"score": 100, "reason": "No findings."}
    assert (after["score"], after["grade"], after["score_with_dismissed"]) == (100, "A", 98)
    gone = after["findings"][0]["dismissed"]
    assert gone["by"] == {
        "user_id": str(roles.user("editor").id),
        "display_name": roles.user("editor").display_name,
    }
    assert (gone["reason"], gone["earlier"]) == (REASON, False)
    assert listed(roles)["items"][0] == after
    again = dismiss(roles, review, wrong["id"], reason="Another reason")
    assert again.json()["findings"][0]["dismissed"] == gone  # dismissed already: unchanged

    response = restore(roles, review, wrong["id"])

    assert response.status_code == 200, response.text
    back = response.json()
    assert back["area_scores"] == review["area_scores"]
    assert (back["score"], back["score_with_dismissed"]) == (98, None)
    assert back["findings"][0]["dismissed"] is None


def test_a_dismissal_without_a_reason_keeps_none(roles: RoleClients, model, warehouse, fake_llm):
    review = one_high_finding(roles, fake_llm)

    response = dismiss(roles, review, review["findings"][0]["id"])

    assert response.status_code == 200, response.text
    assert response.json()["findings"][0]["dismissed"]["reason"] is None


def test_only_editors_change_findings_and_only_on_the_latest_review(
    roles: RoleClients, model, warehouse, fake_llm, clock
):
    first = one_high_finding(roles, fake_llm, "Old one")
    old_id = first["findings"][0]["id"]
    clock.advance(timedelta(minutes=5))  # the second review is the newer
    fake_llm.script(*FOUR_CLEAN)
    assert run(roles).status_code == 202
    latest = listed(roles)["items"][0]
    kept_id = latest["findings"][0]["id"]  # "Old one", not re-checked: kept

    assert dismiss(roles, latest, kept_id, role="viewer").status_code == 403
    assert restore(roles, latest, kept_id, role="viewer").status_code == 403
    assert code(dismiss(roles, first, old_id)) == "not_latest_review"
    assert code(restore(roles, first, old_id)) == "not_latest_review"
    assert dismiss(roles, latest, str(uuid.uuid4())).status_code == 404
    assert dismiss(roles, {"id": str(uuid.uuid4())}, kept_id).status_code == 404
    assert archive(roles).status_code == 204
    assert code(dismiss(roles, latest, kept_id)) == "workspace_archived"


def test_the_next_review_keeps_dismissed_findings_and_tells_the_ai_not_to_file_them(
    roles: RoleClients, model, warehouse, fake_llm, clock
):
    review = one_high_finding(roles, fake_llm)
    wrong = review["findings"][0]
    assert dismiss(roles, review, wrong["id"], reason=REASON).status_code == 200
    clock.advance(timedelta(minutes=5))  # the second review is the newer
    fake_llm.calls.clear()
    fake_llm.script(
        submitted(finding(title="Wrong one, again", severity="high")),
        CLEAN,
        CLEAN,
        CLEAN,
        answered({"duplicates": [[0, 1]]}),  # the new finding repeats the dismissed one
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    shown = passes(fake_llm)
    told = {"title": "Wrong one", "detail": wrong["detail"], "reason": REASON}
    assert shown["Core tables 1/1"]["dismissed_findings"] == [told]
    assert shown["Core area 1/2"]["dismissed_findings"] == [told]
    assert "previous_findings" not in shown["Core area 1/2"]  # never re-checked
    assert "dismissed_findings" not in shown["Mart tables 1/1"]
    merge = next(c for c in fake_llm.calls if "Group the duplicates" in c.messages[-1].content)
    assert '"dismissed": true' in merge.messages[-1].content
    assert "Dropped 1 findings that repeat a dismissed one." in job["log"]
    assert "Kept 1 dismissed findings dismissed." in job["log"]
    [after, _] = listed(roles)["items"]
    [carried] = after["findings"]
    assert (carried["id"], carried["title"]) == (wrong["id"], "Wrong one")
    assert carried["dismissed"]["reason"] == REASON and carried["dismissed"]["earlier"] is True
    assert (after["score"], after["score_with_dismissed"]) == (100, 98)


def during_the_merge(monkeypatch, act) -> None:
    """``act`` runs as the job reaches its merge step: after the passes, before ``store``."""
    merge = ai_review._merge

    def merged(*args, **kwargs):
        act()
        return merge(*args, **kwargs)

    monkeypatch.setattr(ai_review, "_merge", merged)


def test_a_finding_dismissed_while_a_review_runs_stays_dismissed_in_the_new_one(
    roles: RoleClients, model, warehouse, fake_llm, clock, monkeypatch
):
    review = one_high_finding(roles, fake_llm)
    wrong = review["findings"][0]
    clock.advance(timedelta(minutes=5))  # the second review is the newer
    during_the_merge(
        monkeypatch,
        lambda: dismiss(roles, review, wrong["id"], reason=REASON).raise_for_status(),
    )
    fake_llm.script(*FOUR_CLEAN, filed("Grain and additivity"))  # "Wrong one": no verdict

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    [after, _] = listed(roles)["items"]
    [kept] = after["findings"]  # dismissed, not also carried open
    assert (kept["id"], kept["dismissed"]["reason"]) == (wrong["id"], REASON)
    assert (after["score"], after["score_with_dismissed"]) == (100, 98)


def test_a_finding_restored_while_a_review_runs_is_open_in_the_new_one(
    roles: RoleClients, model, warehouse, fake_llm, clock, monkeypatch
):
    review = one_high_finding(roles, fake_llm)
    wrong = review["findings"][0]
    assert dismiss(roles, review, wrong["id"]).status_code == 200
    clock.advance(timedelta(minutes=5))  # the second review is the newer
    during_the_merge(monkeypatch, lambda: restore(roles, review, wrong["id"]).raise_for_status())
    fake_llm.script(*FOUR_CLEAN)

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    [after, _] = listed(roles)["items"]
    [reopened] = after["findings"]
    assert (reopened["title"], reopened["dismissed"]) == ("Wrong one", None)
    assert reopened["id"] != wrong["id"]
    assert (after["score"], after["score_with_dismissed"]) == (98, None)


# -- merging and classification -------------------------------------------------------------


def test_duplicates_across_passes_are_merged_keeping_the_most_severe(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(
        submitted(finding(title="Low copy", severity="low")),
        submitted(finding(title="Other", area="mart")),
        submitted(finding(title="High copy", severity="high")),
        CLEAN,
        answered({"duplicates": [[0, 2]]}),
    )

    job = job_of(roles, run(roles))

    assert "Merged 1 duplicate findings." in job["log"]
    assert [f["title"] for f in listed(roles)["items"][0]["findings"]] == ["High copy", "Other"]


def test_each_finding_is_filed_under_one_fixed_category_and_keeps_its_topic(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(
        submitted(
            finding(title="Formula", category="Incorrect Formula SQL", severity="high"),
            finding(title="Unknown", category="Something"),
            finding(title="Missing", category="Gap"),
        ),
        CLEAN,
        CLEAN,
        CLEAN,
        NO_DUPLICATES,
        answered(
            {
                "categories": [
                    {"index": 0, "category": "KPI formulas"},
                    {"index": 1, "category": "Made up"},
                ]
            }
        ),
    )

    job = job_of(roles, run(roles))

    assert job["status"] == "succeeded", job["log"]
    classify = fake_llm.calls[-1]
    assert classify.json_schema == ai_review.CLASSIFY_SCHEMA and not classify.tools
    [review] = listed(roles)["items"]
    assert [(f["title"], f["category"]) for f in review["findings"]] == [
        ("Formula", "KPI formulas"),
        ("Unknown", "Other"),
        ("Missing", "Other"),
    ]
    assert "topic" not in review["findings"][0]  # stored, not shown


def test_a_failed_classification_files_every_finding_as_other(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(
        submitted(finding(category="KPI formula", title="One")),
        CLEAN,
        CLEAN,
        CLEAN,
        LlmError("bad_request", "down"),
    )

    job = job_of(roles, run(roles))

    assert "Filing findings by category failed (LlmError): they are Other." in job["log"]
    [review] = listed(roles)["items"]
    assert [f["category"] for f in review["findings"]] == ["Other"]


# -- the stored review ----------------------------------------------------------------------


def test_the_score_is_computed_by_rule_from_the_findings(
    roles: RoleClients, model, warehouse, fake_llm
):
    fake_llm.script(
        submitted(finding(title="Formula", severity="high", table_id=warehouse["core"]["id"])),
        CLEAN,
        CLEAN,
        CLEAN,
        filed("KPI formulas"),
    )

    assert run(roles).status_code == 202

    page = listed(roles)
    [review] = page["items"]
    assert review["area_scores"] == {
        "core": {"score": 96, "reason": "Lost 4.5 on KPI formulas (1 high)."},
        "mart": {"score": 100, "reason": "No findings."},
    }
    assert (review["score"], review["grade"]) == (98, "A")  # floor(196 / 2)
    assert review["findings"][0]["table"] == "core.fact_loan"
    assert (review["tables_read"], review["kpis_read"], review["truncated"]) == (2, 0, False)
    assert review["created_by"]["user_id"] == str(roles.user("editor").id)
    assert page["running_job_id"] is None and page["last_failure_at"] is None


def test_the_server_validates_the_findings(roles: RoleClients, model, warehouse, fake_llm):
    long_topic = "A very long category label the AI made up here"
    fake_llm.script(
        submitted(
            finding(area="gold", title="Unknown area"),
            finding(severity="critical", title="Unknown severity"),
            finding(table_id="00000000-0000-0000-0000-000000000001", title="Foreign table"),
            finding(category=long_topic, title="Kept", detail="Ask jane.doe@example.com."),
        ),
        CLEAN,
        CLEAN,
        CLEAN,
        NO_DUPLICATES,
        filed("Governance", "Governance", "Coverage", "Not a category"),
    )

    assert run(roles).status_code == 202

    [review] = listed(roles)["items"]
    assert [f["title"] for f in review["findings"]] == ["Foreign table", "Kept"]
    foreign, kept = review["findings"]
    assert foreign["table_id"] is None and foreign["table"] is None
    assert (foreign["category"], kept["category"]) == ("Coverage", "Other")
    assert "jane.doe@example.com" not in kept["detail"] and "redacted" in kept["detail"]
    record = evaluation_service._findings([finding(category="Privacy", topic=long_topic)], {})
    assert (record[0]["category"], record[0]["topic"]) == ("Privacy", long_topic[:40])


def test_an_unexpected_error_saving_fails_the_job_with_a_short_reason(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    def broken(*args, **kwargs):
        raise RuntimeError("connection reset by peer at 10.0.0.1")

    monkeypatch.setattr(evaluation_service.EvaluationService, "store", broken)
    fake_llm.script(*FOUR_CLEAN)

    job = job_of(roles, run(roles))

    assert job["status"] == "failed"
    assert listed(roles)["last_failure_reason"] == "The review could not be saved."


def test_a_resumed_job_that_already_stored_its_review_never_stores_another(
    roles: RoleClients, model, warehouse, fake_llm, app
):
    from types import SimpleNamespace

    from dawam.modules.assistant.api import assistant_service

    fake_llm.script(*FOUR_CLEAN)
    started = run(roles)
    job_id = started.json()["job_id"]
    calls = len(fake_llm.calls)
    results: list[dict] = []
    ctx = SimpleNamespace(
        job_id=uuid.UUID(job_id),
        checkpoint=None,
        cancelled=False,
        log=lambda line: None,
        progress=lambda value: None,
        save_checkpoint=lambda state: None,
        set_result=results.append,
    )
    params = {"workspace_id": str(roles.workspace_id), "user_id": str(roles.user("editor").id)}

    assistant_service(SimpleNamespace(app=app)).ai_review().run(params, ctx)

    assert len(fake_llm.calls) == calls  # the model is not asked again
    [review] = listed(roles)["items"]
    assert results == [{"review_id": review["id"], "findings": 0}]


def test_a_review_never_changes_the_checks_score(roles: RoleClients, model, warehouse, fake_llm):
    before = roles.client("viewer").get(f"{dw(roles)}/score").json()
    fake_llm.script(submitted(finding(severity="high")), CLEAN, CLEAN, CLEAN)

    assert run(roles).status_code == 202

    after = roles.client("viewer").get(f"{dw(roles)}/score").json()
    assert (after["score"], after["grade"], after["failed_checks"]) == (
        before["score"],
        before["grade"],
        before["failed_checks"],
    )


# -- the agent ---------------------------------------------------------------------------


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
    "write_plan",
    "update_plan",
    "render_diagram",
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
    } == ai_review.REVIEW_TOOLS
    level(roles, "samples")
    fake_llm.script(*FOUR_CLEAN)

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
        *FOUR_CLEAN,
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
    fake_llm.script(*FOUR_CLEAN)
    assert run(roles).status_code == 202
    clock.advance(timedelta(minutes=5))
    fake_llm.script(*[Reply(text="Sorry, I can't.")] * 8)

    assert run(roles).status_code == 202

    page = listed(roles)
    assert len(page["items"]) == 1  # the review before it stays
    assert page["last_failure_at"] is not None
    assert page["last_failure_reason"] == "The AI finished without submitting a review."

    clock.advance(timedelta(minutes=5))
    fake_llm.script(*FOUR_CLEAN)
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
        *FOUR_CLEAN,  # the job, run inline
        Reply(text="Started."),
    )
    editor = roles.client("editor")

    events = ask(editor, roles, conversation(editor, roles), "Review my warehouse")

    [(_, started)] = [e for e in events if e[0] == "tool"]
    assert started["name"] == "evaluate_dw" and started["status"] == "ok"
    [review] = listed(roles)["items"]
    assert review["area_scores"]["core"]["score"] == 100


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
    fake_llm.script(
        submitted(finding(severity="high")), CLEAN, CLEAN, CLEAN, filed("Grain and additivity")
    )
    assert run(roles).status_code == 202

    status, seen = use(roles, fake_llm, "get_ai_review")

    assert status == "ok"
    review = payload(seen)
    assert (review["score"], review["grade"]) == (98, "A")  # floor((96 + 100) / 2)
    assert review["area_scores"]["core"] == {
        "score": 96,
        "reason": "Lost 4.5 on Grain and additivity (1 high).",
    }
    assert review["not_scored"] == ["kpis", "staging"]
    [read] = review["findings"]
    assert (read["index"], read["title"], read["category"]) == (
        0,
        "Grain is ambiguous",
        "Grain and additivity",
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
