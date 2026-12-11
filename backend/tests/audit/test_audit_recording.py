"""What the Audit page lists for jobs, files, Source Systems and the Data Warehouse setup:
one entry per object, with who (by name), how, the object's name and old -> new values."""

from __future__ import annotations

from datetime import timedelta

import pytest

from dawam.modules.audit import acting_via
from dawam.modules.jobs import InlineJobRunner, JobService, QueuedJobRunner
from tests.audit.trail import listed, summary
from tests.roles import RoleClients


def noop(params, ctx):
    pass


@pytest.fixture
def queued(app, clock) -> JobService:
    runner = QueuedJobRunner()
    runner.register("extract", noop)
    runner.register("assistant_task", noop)
    return JobService(app.state.engine, runner=runner, clock=clock)


def start(jobs: JobService, roles: RoleClients, job_type="extract", title="Extract crm"):
    roles.client("editor")
    return jobs.submit(
        roles.workspace_id, job_type, {}, title=title, created_by=roles.user("editor").id
    )


# -- jobs ---------------------------------------------------------------------------------


def test_a_job_start_and_cancel_are_plain_actions_named_by_the_title(queued, roles, clock):
    job = start(queued, roles)
    clock.advance(timedelta(minutes=1))

    cancelled = roles.client("owner").post(f"/api/v1/jobs/{job.id}/cancel")

    assert cancelled.status_code == 200, cancelled.text
    entries = listed(roles)
    assert [summary(e) for e in entries] == [
        ("cancel", "job", "Extract crm", "Owner", "user"),
        ("start", "job", "Extract crm", "Editor", "user"),
    ]
    assert all(e["old"] is None and e["new"] is None for e in entries)
    assert [e["entity_id"] for e in entries] == [str(job.id)] * 2


def test_a_job_the_assistant_starts_is_the_members_via_ai_and_never_shows_the_request(
    queued, roles
):
    request = "Rename every column of the customers table to Spanish"
    with acting_via("ai"):
        start(queued, roles, job_type="assistant_task", title=request)

    [entry] = listed(roles)
    assert summary(entry) == ("start", "job", "Assistant task", "Editor", "ai")
    assert request not in str(entry)


def test_archiving_cancels_each_active_job_as_the_member_who_archived(queued, roles):
    first, second = start(queued, roles), start(queued, roles, title="Extract erp")

    response = roles.client("owner").post(f"/api/v1/workspaces/{roles.workspace_id}/archive")

    assert response.status_code == 204
    cancels = listed(roles, action="cancel")
    assert {e["entity_id"] for e in cancels} == {str(first.id), str(second.id)}
    assert {(e["actor_name"], e["via"]) for e in cancels} == {("Owner", "user")}
    assert all(e["new"] == {"cause": "workspace_archived"} for e in cancels)
    assert len(listed(roles)) == 4  # still readable once archived


def test_indexing_an_uploaded_file_is_started_by_the_system(roles):
    system = roles.client("owner").post(
        f"/api/v1/workspaces/{roles.workspace_id}/systems", json={"name": "Core", "code": "cbs"}
    )
    system_id = system.json()["id"]
    files = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id}/files"

    uploaded = roles.client("editor").post(
        files, files={"file": ("glossary.txt", b"Dormant: no activity", "text/plain")}
    )
    assert uploaded.status_code == 201, uploaded.text
    file_id = uploaded.json()["id"]
    deleted = roles.client("editor").delete(
        f"/api/v1/workspaces/{roles.workspace_id}/files/{file_id}"
    )
    assert deleted.is_success, deleted.text

    entries = [summary(e) for e in listed(roles)]
    assert ("delete", "file", "cbs / glossary.txt", "Editor", "user") in entries
    assert ("upload", "file", "cbs / glossary.txt", "Editor", "user") in entries
    assert ("start", "job", "Index document: glossary.txt", None, "system") in entries
    assert [e["actor_id"] for e in listed(roles, actor="system")] == [None]


# -- Source Systems -------------------------------------------------------------------------


def test_a_source_system_is_added_renamed_given_a_new_code_edited_and_deleted(roles, clock):
    base = f"/api/v1/workspaces/{roles.workspace_id}/systems"
    owner = roles.client("owner")
    made = owner.post(base, json={"name": "CRM", "code": "crm"}).json()
    path = f"{base}/{made['id']}"

    def later():
        clock.advance(timedelta(minutes=1))

    later()
    renamed = owner.patch(path, json={"version": 1, "name": "Customer CRM"}).json()
    later()
    recoded = owner.patch(path, json={"version": renamed["version"], "code": "crm2"}).json()
    later()
    owner.patch(path, json={"version": recoded["version"], "description": "Sales CRM"})
    later()
    assert owner.delete(path).is_success

    entries = listed(roles)
    assert [(e["action"], e["object_name"]) for e in entries] == [
        ("delete", "crm2"),
        ("edit", "crm2"),
        ("rename", "crm2"),
        ("rename", "crm"),
        ("add", "crm"),
    ]
    _, edited, code, name, added = entries
    assert (name["old"], name["new"]) == ({"name": "CRM"}, {"name": "Customer CRM"})
    assert (code["old"], code["new"]) == ({"code": "crm"}, {"code": "crm2"})
    assert (edited["old"], edited["new"]) == ({"description": ""}, {"description": "Sales CRM"})
    assert added["old"] is None and added["new"]["code"] == "crm"


# -- Data Warehouse setup ---------------------------------------------------------------------


def test_the_data_warehouse_setup_and_its_changes_are_edits(roles, clock):
    url = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse"
    made = roles.client("editor").post(url, json={"target_platform": "postgresql"})
    assert made.status_code == 201, made.text
    clock.advance(timedelta(minutes=1))

    edited = roles.client("editor").patch(
        url,
        json={
            "version": made.json()["version"],
            "naming_rules": {"case_style": "upper"},
            "layer_schemas": {"staging": "stg", "core": "core", "mart": "mart"},
        },
    )

    assert edited.status_code == 200, edited.text
    change, setup = listed(roles)
    assert summary(change) == ("edit", "data_warehouse", "Data Warehouse", "Editor", "user")
    assert change["old"] == {"schemas.staging": "staging", "naming_rules.case_style": "lower"}
    assert change["new"] == {"schemas.staging": "stg", "naming_rules.case_style": "upper"}
    assert setup["old"] is None and setup["new"]["target_platform"] == "postgresql"


def test_a_job_runner_that_runs_inline_still_audits_once(app, clock, roles):
    runner = InlineJobRunner()
    runner.register("extract", noop)
    start(JobService(app.state.engine, runner=runner, clock=clock), roles)

    assert [e["action"] for e in listed(roles)] == ["start"]
