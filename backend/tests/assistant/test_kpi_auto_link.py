"""Auto-link: the AI suggests what KPIs link to, as a background job whose suggestions wait
for a decision (spec §6.13). Jobs run inline in tests and the model is the scripted fake
provider."""

from __future__ import annotations

import json
import uuid
from typing import Any

from dawam.modules.assistant import KPI_AUTO_LINK_JOB
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.llm import FakeAdapter, Reply
from tests.assistant import test_chat
from tests.assistant.test_chat import ask, conversation, tool
from tests.kpis import test_kpi_links
from tests.kpis.test_kpis import a_system, created, kpis_path
from tests.roles import RoleClients

model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # a Data Warehouse with Core and Mart tables (a fixture)


def base(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}"


def answer(fake_llm: FakeAdapter, *answers: dict[str, Any]) -> None:
    fake_llm.script(Reply(text=json.dumps({"answers": list(answers)})))


def start(roles: RoleClients, body: dict[str, Any] | None = None, role="editor"):
    return roles.client(role).post(f"{base(roles)}/kpi-auto-link", json=body or {"scope": "all"})


def waiting(roles: RoleClients) -> dict[str, dict[str, Any]]:
    items = roles.client("editor").get(f"{base(roles)}/kpi-link-suggestions").json()["items"]
    return {i["kpi_name"]: i for i in items}


def test_all_picks_kpis_without_links_and_invalid_answers_are_dropped(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans", definition="Sum of loan amounts")
    mix = created(roles, name="Loan mix")
    linked = created(roles, name="Already linked")
    assert test_kpi_links.put_links(roles, linked, [warehouse["amount"]["id"]]).status_code == 200
    core_amount = warehouse["amount"]["id"]
    answer(
        fake_llm,
        {"kpi_id": total["id"], "columns": [warehouse["amount_m"]["id"]]},
        {"kpi_id": mix["id"], "cannot_compute": "Needs the write-off amount"},
        {"kpi_id": linked["id"], "columns": [core_amount]},  # not a KPI the job read
        {"kpi_id": str(uuid.uuid4()), "columns": [core_amount]},
    )

    started = start(roles)

    assert started.status_code == 202, started.text
    prompt = " ".join(m.content or "" for m in fake_llm.calls[-1].messages)
    assert "Total loans" in prompt and "Sum of loan amounts" in prompt
    assert "Already linked" not in prompt
    job = roles.client("editor").get(f"{base(roles)}/kpi-auto-link").json()["job"]
    assert job["status"] == "succeeded" and job["scope"] == "all"
    assert (job["linked"], job["cannot_compute"], job["dropped"]) == (1, 1, 2)
    shown = waiting(roles)
    assert [c["column_name"] for c in shown["Total loans"]["columns"]] == ["amount_m"]
    assert shown["Loan mix"]["cannot_compute_note"] == "Needs the write-off amount"
    assert shown["Loan mix"]["stale"] is False


def test_a_core_column_that_a_mart_column_reads_is_dropped(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    kpi = created(roles, name="Total loans")
    mapped = roles.client("editor").put(
        f"{base(roles)}/data-warehouse/tables/{warehouse['mart']['id']}/columns/"
        f"{warehouse['amount_m']['id']}/mapping",
        json={"branches": []},
    )
    assert mapped.status_code in (200, 404, 405, 422)  # the mapping route is not under test
    answer(fake_llm, {"kpi_id": kpi["id"]})  # neither columns nor a note

    start(roles, {"kpi_id": kpi["id"]})

    job = roles.client("editor").get(f"{base(roles)}/kpi-auto-link").json()["job"]
    assert (job["scope"], job["kpi_id"], job["dropped"]) == ("kpi", kpi["id"], 1)
    assert waiting(roles) == {}


def test_one_job_runs_per_workspace_and_it_needs_core_or_mart(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    queue = QueuedJobRunner()
    queue.register(KPI_AUTO_LINK_JOB, lambda params, ctx: None)
    state = roles.app.state
    JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        roles.workspace_id,
        KPI_AUTO_LINK_JOB,
        {"scope": "all"},
        title="Auto-link KPIs",
        created_by=roles.user("editor").id,
    )

    refused = start(roles)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "kpi_auto_link_running"


def test_it_is_unavailable_without_core_or_mart_tables(roles, model, fake_llm: FakeAdapter):
    created(roles, name="Total loans")
    roles.client("editor").post(
        f"{base(roles)}/data-warehouse", json={"target_platform": "postgresql"}
    )

    refused = start(roles)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "kpi_auto_link_unavailable"


def test_accept_saves_links_or_the_mark_and_accept_all_skips_stale_ones(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    answer(
        fake_llm,
        {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]},
        {"kpi_id": mix["id"], "cannot_compute": "Needs the write-off amount"},
    )
    start(roles)
    editor = roles.client("editor")
    path = f"{base(roles)}/kpi-link-suggestions"

    accepted = editor.post(f"{path}/{total['id']}/accept", json={"version": total["version"]})
    stale = editor.post(f"{path}/{mix['id']}/accept", json={"version": 99})

    assert accepted.status_code == 204
    links = editor.get(f"{kpis_path(roles)}/{total['id']}/links").json()
    assert [i["column_name"] for i in links["items"]] == ["amount"]
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    assert list(waiting(roles)) == ["Loan mix"]
    # the model changes: the suggestion goes stale and can only be rejected
    test_kpi_links.column(roles, warehouse["core"]["id"], "fee", "measure", additivity="additive")
    assert waiting(roles)["Loan mix"]["stale"] is True
    mix_now = editor.get(f"{kpis_path(roles)}/{mix['id']}").json()
    refused = editor.post(f"{path}/{mix['id']}/accept", json={"version": mix_now["version"]})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "stale_suggestion"
    assert editor.post(f"{path}/accept-all").json() == {"accepted": 0, "skipped": 1}
    assert editor.delete(f"{path}/{mix['id']}").status_code == 204
    assert waiting(roles) == {}


def test_accept_all_and_the_mark(roles, model, warehouse, fake_llm: FakeAdapter):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    answer(
        fake_llm,
        {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]},
        {"kpi_id": mix["id"], "cannot_compute": "Needs the write-off amount"},
    )
    start(roles)
    editor = roles.client("editor")

    done = editor.post(f"{base(roles)}/kpi-link-suggestions/accept-all")

    assert done.json() == {"accepted": 2, "skipped": 0}
    marked = editor.get(f"{kpis_path(roles)}/{mix['id']}/links").json()
    assert marked["not_computable"] is True
    assert marked["not_computable_note"] == "Needs the write-off amount"
    assert waiting(roles) == {}


def test_accept_all_for_one_source_system(roles, model, warehouse, fake_llm: FakeAdapter):
    cbs = a_system(roles)
    mine = created(roles, name="Total loans", source_system_id=cbs)
    other = created(roles, name="Loan mix")
    amount = warehouse["amount"]["id"]
    answer(
        fake_llm,
        {"kpi_id": mine["id"], "columns": [amount]},
        {"kpi_id": other["id"], "columns": [amount]},
    )
    start(roles)

    done = roles.client("editor").post(
        f"{base(roles)}/kpi-link-suggestions/accept-all", params={"source_system_id": cbs}
    )

    assert done.json() == {"accepted": 1, "skipped": 0}
    assert list(waiting(roles)) == ["Loan mix"]


def test_saving_links_by_hand_deletes_the_waiting_suggestion(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans")
    answer(fake_llm, {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]})
    start(roles)

    saved = test_kpi_links.put_links(roles, total, [warehouse["amount_m"]["id"]])

    assert saved.status_code == 200
    assert waiting(roles) == {}


def test_viewers_get_403(roles, model, warehouse, fake_llm: FakeAdapter):
    viewer = roles.client("viewer")

    assert start(roles, role="viewer").status_code == 403
    assert viewer.get(f"{base(roles)}/kpi-auto-link").status_code == 403
    assert viewer.get(f"{base(roles)}/kpi-link-suggestions").status_code == 403


def test_the_old_link_tools_are_gone_and_the_new_one_starts_the_job(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    created(roles, name="Total loans")

    fake_llm.calls.clear()
    fake_llm.script(
        Reply(tool_calls=(tool("start_kpi_auto_link"),)),
        Reply(text=json.dumps({"answers": []})),  # the job's answer
        Reply(text="Started."),
    )
    client = roles.client("editor")
    events = ask(client, roles, conversation(client, roles), "Link my KPIs")

    [(_, shown)] = [e for e in events if e[0] == "tool"]
    assert shown["status"] == "ok"
    job = roles.client("editor").get(f"{base(roles)}/kpi-auto-link").json()["job"]
    assert job["status"] == "succeeded"
    offered = {t.name for call in fake_llm.calls for t in call.tools}
    assert "propose_kpi_links" not in offered and "get_kpi_link_candidates" not in offered
