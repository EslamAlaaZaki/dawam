"""Suggest KPIs for one Source System as a background job (spec §6.13, story 75).

The server pins the scope: the job's model gets lookup tools for that system only (no
``system_id`` argument it could set) and every KPI under it in every review state; a
suggestion based on a table outside the system is dropped and counted. Zero suggestions is a
normal outcome; one job runs per system at a time; owners and editors only. Jobs run inline
in tests and the model is the scripted fake provider.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.assistant import KPI_SUGGEST_JOB, kpi_suggestions
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.kpis import KpiService, KpiSuggestion
from dawam.modules.llm import FakeAdapter, Reply
from dawam.modules.sources import SourceSystemService
from dawam.modules.sources.tables import ColumnProfileRecord, SrcColumnRecord
from dawam.modules.workspaces import WorkspaceService
from tests.assistant import test_chat
from tests.assistant.test_chat import tool
from tests.authz.matrix import snapshot_id, system_id
from tests.kpis.test_kpis import created
from tests.lineage.test_lineage import dw
from tests.lineage.test_lineage import table as dw_table
from tests.roles import RoleClients

model = test_chat.model
settings = test_chat.settings

TABLE = "public.accounts"
"""The one table of the stand-in source the Source System is extracted from."""
COLUMN = f"{TABLE}.id"
"""One of its two columns (the other is ``national_id``)."""


def path(roles: RoleClients, system: Any) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}/systems/{system}/kpi-suggestions"


def scoped_system(roles: RoleClients) -> str:
    """The Source System with a Snapshot of ``public.accounts``."""
    snapshot_id(roles)
    return str(system_id(roles))


def other_system(roles: RoleClients) -> str:
    response = roles.client("owner").post(
        f"/api/v1/workspaces/{roles.workspace_id}/systems", json={"name": "CRM", "code": "crm"}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def idea(name: str, *based_on: str) -> dict[str, Any]:
    return {"name": name, "rationale": "The accounts table holds it.", "based_on": list(based_on)}


def run(roles: RoleClients, system: str, role: str = "editor") -> dict[str, Any]:
    """Start the job (it runs inline) and read its outcome."""
    client = roles.client(role)
    started = client.post(path(roles, system))
    assert started.status_code == 202, started.text
    latest = client.get(path(roles, system))
    assert latest.status_code == 200, latest.text
    return latest.json()["job"]


def kpis(roles: RoleClients, system: str) -> list[dict[str, Any]]:
    response = roles.client("owner").get(
        f"/api/v1/workspaces/{roles.workspace_id}/kpis",
        params={"review": "all", "source_system_id": system},
    )
    return response.json()["items"]


def test_the_scope_is_pinned_and_out_of_scope_suggestions_are_dropped_and_counted(
    roles, model, fake_llm: FakeAdapter
):
    system = scoped_system(roles)
    crm = other_system(roles)
    fake_llm.calls.clear()
    suggestions = [
        idea("Accounts opened", "PUBLIC.Accounts.ID"),
        idea("Churn", "crm.customers.id"),
        idea("Mixed", COLUMN, "crm.customers.id"),
        idea("No columns"),
    ]
    # The model names another system: the job runs suggest_kpis with its own anyway.
    fake_llm.script(
        Reply(tool_calls=(tool("suggest_kpis", suggestions=suggestions, system_id=crm),)),
        Reply(text="Suggested one KPI."),
    )

    job = run(roles, system)

    assert job["status"] == "succeeded"
    assert (job["created"], job["dropped"], job["skipped"]) == (1, 3, 0)
    [kpi] = kpis(roles, system)
    assert kpi["name"] == "Accounts opened" and kpi["review_state"] == "suggested"
    assert kpi["origin"] == "ai" and kpi["based_on"] == [COLUMN]
    assert kpis(roles, crm) == []
    offered = {t.name: t for t in fake_llm.calls[0].tools}
    # Profiles and documents are offered too when the Workspace shares them with the AI.
    lookups = {
        "search_workspace",
        "get_object",
        "get_relationships",
        "suggest_kpis",
        "list_kpis",
        "find_columns",
        "get_kpi_coverage",
    }
    assert lookups <= set(offered) <= lookups | {"get_profile", "search_documents"}
    assert all("system_id" not in t.parameters["properties"] for t in offered.values())


def test_the_per_system_job_gets_60_tool_calls(roles, model, fake_llm: FakeAdapter, monkeypatch):
    system = scoped_system(roles)
    caps: list[int] = []
    real = kpi_suggestions.run_agent

    def run_agent(*args: Any, **kwargs: Any) -> Any:
        caps.append(kwargs["max_tool_calls"])
        return real(*args, **kwargs)

    monkeypatch.setattr(kpi_suggestions, "run_agent", run_agent)
    fake_llm.script(Reply(text="Nothing new fits."))

    run(roles, system)

    assert caps == [60]


def test_a_lookup_reads_the_jobs_system_whatever_the_model_names(
    roles, model, fake_llm: FakeAdapter
):
    system = scoped_system(roles)
    crm = other_system(roles)
    fake_llm.calls.clear()
    fake_llm.script(
        Reply(tool_calls=(tool("search_workspace", query="accounts", system_id=crm),)),
        Reply(text="Nothing new."),
    )

    run(roles, system)

    result = fake_llm.calls[1].messages[-1].content or ""
    assert "accounts" in result and system in result


def test_every_kpi_of_the_system_in_every_state_reaches_the_prompt(
    roles, model, fake_llm: FakeAdapter
):
    system = scoped_system(roles)
    owner = roles.client("owner")
    base = f"/api/v1/workspaces/{roles.workspace_id}/kpis"
    live = owner.post(
        base, json={"name": "Live KPI", "definition": "Added by hand", "source_system_id": system}
    )
    assert live.status_code == 201, live.text
    state = roles.app.state
    workspaces = WorkspaceService(state.engine, clock=state.services.clock)
    KpiService(
        state.engine,
        workspaces=workspaces,
        systems=SourceSystemService(
            state.engine, workspaces=workspaces, clock=state.services.clock
        ),
        clock=state.services.clock,
    ).suggest(
        roles.user("owner"),
        roles.workspace_id,
        [
            KpiSuggestion(name=name, rationale="r", based_on=(COLUMN,))
            for name in ("Waiting KPI", "Accepted KPI", "Rejected KPI")
        ],
        source_system_id=system,
    )
    ids = {k["name"]: k["id"] for k in kpis(roles, system)}
    assert owner.post(f"{base}/{ids['Accepted KPI']}/accept").status_code == 200
    assert owner.post(f"{base}/{ids['Rejected KPI']}/reject").status_code == 200
    owner.post(base, json={"name": "Warehouse KPI"})  # another scope: not listed
    fake_llm.calls.clear()
    fake_llm.script(Reply(text="Nothing new."))

    run(roles, system)

    task = fake_llm.calls[0].messages[-1].content or ""
    for line in (
        "[live] Live KPI: Added by hand",
        "[suggested] Waiting KPI",
        "[accepted] Accepted KPI",
        "[rejected] Rejected KPI",
    ):
        assert line in task
    assert "Warehouse KPI" not in task and TABLE in task


def profile(roles: RoleClients, column: str, *, rows: int, null_pct: float) -> None:
    """A profile of the stand-in source's ``column`` (of ``public.accounts``)."""
    with Session(roles.app.state.engine) as db, db.begin():
        found = db.scalars(sa.select(SrcColumnRecord.id).where(SrcColumnRecord.name == column))
        for column_id in found:
            db.add(
                ColumnProfileRecord(
                    id=uuid.uuid4(),
                    src_column_id=column_id,
                    row_count=rows,
                    row_cap=100_000,
                    null_pct=null_pct,
                    profiled_at=datetime.now(UTC),
                )
            )


def test_a_suggestion_reading_an_empty_column_is_dropped(roles, model, fake_llm: FakeAdapter):
    system = scoped_system(roles)
    profile(roles, "national_id", rows=500, null_pct=100.0)  # every value is null
    profile(roles, "id", rows=500, null_pct=0.0)
    fake_llm.script(
        Reply(
            tool_calls=(
                tool(
                    "suggest_kpis",
                    suggestions=[
                        idea("Identified accounts", f"{TABLE}.national_id"),
                        idea("Accounts", COLUMN),
                    ],
                ),
            )
        ),
        Reply(text="Done."),
    )

    job = run(roles, system)

    assert (job["created"], job["dropped"]) == (1, 1)
    assert [k["name"] for k in kpis(roles, system)] == ["Accounts"]
    sent = fake_llm.calls[1].messages[-1].content or ""
    assert "public.accounts.national_id holds no data" in sent


def test_a_dropped_suggestion_corrected_in_a_fix_round_is_not_counted_dropped(
    roles, model, fake_llm: FakeAdapter
):
    system = scoped_system(roles)
    wrong, fixed = idea("Accounts", f"{TABLE}.balance"), idea("Accounts", COLUMN)
    fake_llm.script(
        Reply(tool_calls=(tool("suggest_kpis", suggestions=[wrong]),)),
        Reply(tool_calls=(tool("suggest_kpis", suggestions=[fixed]),)),
        Reply(text="Done."),
    )

    job = run(roles, system)

    assert (job["created"], job["dropped"], job["skipped"]) == (1, 0, 0)
    assert kpis(roles, system)[0]["based_on"] == [COLUMN]


def test_fix_rounds_stop_after_two(roles, model, fake_llm: FakeAdapter):
    system = scoped_system(roles)
    wrong = idea("Accounts", f"{TABLE}.balance")
    fake_llm.script(
        *(Reply(tool_calls=(tool("suggest_kpis", suggestions=[wrong]),)) for _ in range(4)),
        Reply(text="Done."),
    )

    job = run(roles, system)

    assert (job["created"], job["dropped"]) == (0, 1)
    answers = [m.content or "" for m in fake_llm.calls[-1].messages if m.role == "tool"]
    assert sum('"dropped"' in a for a in answers) == 3  # the first answer and 2 fix rounds
    assert '"finished"' in answers[-1]


def test_zero_suggestions_is_a_normal_outcome(roles, model, fake_llm: FakeAdapter):
    system = scoped_system(roles)
    fake_llm.script(Reply(text="Nothing differs from the KPIs already here."))

    job = run(roles, system)

    assert job["status"] == "succeeded" and job["error"] is None
    assert (job["created"], job["dropped"], job["skipped"]) == (0, 0, 0)


def test_one_job_runs_per_system_at_a_time(roles, model, fake_llm: FakeAdapter):
    system = scoped_system(roles)
    crm = other_system(roles)
    queue = QueuedJobRunner()
    queue.register(KPI_SUGGEST_JOB, lambda params, ctx: None)
    state = roles.app.state
    waiting = JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        roles.workspace_id,
        KPI_SUGGEST_JOB,
        {"source_system_id": system},
        title="Suggest KPIs",
        created_by=roles.user("editor").id,
    )
    editor = roles.client("editor")

    refused = editor.post(path(roles, system))

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "kpi_suggestions_running"
    assert editor.get(path(roles, system)).json()["job"]["job_id"] == str(waiting.id)
    fake_llm.script(Reply(text="Nothing new."))
    assert editor.post(path(roles, crm)).status_code == 202  # another system's may start


def test_viewers_cannot_start_or_read_it(roles, model, fake_llm: FakeAdapter):
    system = scoped_system(roles)
    viewer = roles.client("viewer")

    assert viewer.post(path(roles, system)).status_code == 403
    assert viewer.get(path(roles, system)).status_code == 403
    assert roles.client("owner").get(path(roles, system)).json() == {"job": None}


def test_starting_a_job_without_an_agent_model_is_refused(roles, fake_llm: FakeAdapter):
    system = scoped_system(roles)  # no model assigned to the Workspace

    response = roles.client("editor").post(path(roles, system))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "model_role_unassigned"
    assert kpis(roles, system) == []


def test_get_object_reads_only_source_objects_whatever_the_id(roles, model, fake_llm: FakeAdapter):
    system = scoped_system(roles)
    setup = roles.client("editor").post(dw(roles), json={"target_platform": "postgresql"})
    assert setup.status_code == 201, setup.text
    core = dw_table(roles, "fact_orders", "core")
    kpi = created(roles, name="Revenue")
    fake_llm.calls.clear()
    fake_llm.script(
        Reply(
            tool_calls=(
                tool("get_object", id=core["id"]),
                tool("get_object", id=kpi["id"], kind="table"),
            )
        ),
        Reply(text="Nothing new."),
    )

    run(roles, system)

    results = " ".join(m.content or "" for m in fake_llm.calls[1].messages[-2:])
    assert "Only source objects are read here." in results
    assert "The KPIs of this scope are listed in the task." in results
    assert "fact_orders" not in results and "Revenue" not in results
