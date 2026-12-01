"""The assistant's get_jobs tool: background jobs in the Workspace, listed or in detail."""

from __future__ import annotations

from typing import Any

from dawam.modules.jobs import InlineJobRunner, JobService
from tests.assistant import test_chat
from tests.assistant.test_source_tools import payload, use
from tests.roles import RoleClients

model = test_chat.model  # the assistant's model (a fixture)


def _ok(params: dict[str, Any], ctx: Any) -> None:
    for n in range(30):
        ctx.log(f"step {n}")
    ctx.set_result({"tables": 3})


def _boom(params: dict[str, Any], ctx: Any) -> None:
    raise RuntimeError("the connection was refused")


def run_jobs(roles: RoleClients) -> tuple[Any, Any]:
    runner = InlineJobRunner()
    runner.register("extract", _ok)
    runner.register("profile", _boom)
    state = roles.app.state
    jobs = JobService(state.engine, runner=runner, clock=state.services.clock)
    good = jobs.submit(
        roles.workspace_id,
        "extract",
        {"secret": "hunter2"},
        title="Extract Core",
        created_by=roles.user("editor").id,
    )
    bad = jobs.submit(
        roles.workspace_id,
        "profile",
        {},
        title="Profile Core",
        created_by=roles.user("owner").id,
    )
    return good, bad


def test_the_list_shows_rows_with_the_error_and_filters(roles: RoleClients, model, fake_llm):
    good, bad = run_jobs(roles)

    status, seen = use(roles, fake_llm, "get_jobs")

    assert status == "ok"
    rows = {r["id"]: r for r in payload(seen)["jobs"]}
    assert set(rows) == {str(good.id), str(bad.id)}
    assert rows[str(bad.id)]["status"] == "failed"
    assert "refused" in rows[str(bad.id)]["error"]
    assert rows[str(good.id)]["status"] == "succeeded"
    assert rows[str(good.id)]["open"] == {"tool": "get_jobs", "id": str(good.id)}
    assert "hunter2" not in seen and "params" not in rows[str(good.id)]

    failed = payload(use(roles, fake_llm, "get_jobs", status="failed")[1])["jobs"]
    assert [r["id"] for r in failed] == [str(bad.id)]
    typed = payload(use(roles, fake_llm, "get_jobs", type="extract")[1])["jobs"]
    assert [r["id"] for r in typed] == [str(good.id)]
    mine = payload(use(roles, fake_llm, "get_jobs", "editor", started_by_me=True)[1])["jobs"]
    assert [r["id"] for r in mine] == [str(good.id)]
    later = payload(use(roles, fake_llm, "get_jobs", since="2999-01-01T00:00:00Z")[1])
    assert later == {"jobs": []}


def test_the_detail_gives_result_and_a_short_log_tail(roles: RoleClients, model, fake_llm):
    good, bad = run_jobs(roles)

    detail = payload(use(roles, fake_llm, "get_jobs", id=str(good.id))[1])
    assert detail["result"] == {"tables": 3} and detail["attempts"] == 1
    assert len(detail["log_tail"]) == 20 and detail["log_tail"][-1].endswith("step 29")
    assert "params" not in detail and "checkpoint" not in detail

    failed = payload(use(roles, fake_llm, "get_jobs", id=str(bad.id))[1])
    assert failed["status"] == "failed" and "refused" in failed["error"]


def test_an_unknown_job_is_reported_as_an_error(roles: RoleClients, model, fake_llm):
    status, _ = use(roles, fake_llm, "get_jobs", id="00000000-0000-0000-0000-000000000000")

    assert status == "error"


def test_a_naive_since_counts_as_utc(roles: RoleClients, model, fake_llm):
    run_jobs(roles)

    later = payload(use(roles, fake_llm, "get_jobs", since="2999-01-01T00:00:00")[1])
    earlier = payload(use(roles, fake_llm, "get_jobs", since="2000-01-01T00:00:00")[1])

    assert later == {"jobs": []} and len(earlier["jobs"]) == 2


def test_a_long_log_line_is_redacted_before_it_is_cut(roles: RoleClients, model, fake_llm):
    runner = InlineJobRunner()
    email = "jane.doe@example.com"
    runner.register("extract", lambda p, ctx: ctx.log("x" * 290 + " " + email))
    state = roles.app.state
    job = JobService(state.engine, runner=runner, clock=state.services.clock).submit(
        roles.workspace_id, "extract", {}, title="T", created_by=roles.user("owner").id
    )

    seen = use(roles, fake_llm, "get_jobs", id=str(job.id))[1]

    assert "jane" not in seen and "example.com" not in seen
