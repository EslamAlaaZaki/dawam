"""The assistant and a Source System's relationships (spec §6.16, #676).

The model reads the inferred relationships (``get_relationships``) and starts the Find
relationships job (``find_relationships``), the same start as the button; it never accepts
or rejects one, and no Change Set is made: the member decides each suggestion in the
Relationships tab. Reading uses a scratch PostgreSQL database where ``orders.customer_id``
-> ``customers.id`` is an undeclared relationship that inference suggests; starting uses a
Schema Import (no Connection). Jobs run inline, so the inference job's own model call comes
from the same scripted fake provider, between the chat's tool call and its final answer.
"""

from __future__ import annotations

from typing import Any

import pytest

from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.llm import Reply
from dawam.modules.sources import INFER_JOB
from tests.assistant import test_chat
from tests.assistant.test_chat import ask, conversation, tool, tool_names
from tests.assistant.test_source_tools import level, payload, system_id, use
from tests.roles import RoleClients
from tests.sources import test_extraction
from tests.sources.test_catalog_suggestions import imported
from tests.sources.test_extraction import add_system, connect, extract
from tests.sources.test_relationship_inference import SOURCE, by_link, guesses, listed, run

scratch_source = test_extraction.scratch_source
model = test_chat.model

ORDERS = ("public.orders.customer_id", "public.customers.id")


@pytest.fixture
def source(roles: RoleClients, scratch_source) -> str:
    """An extracted system with its relationships inferred; the Workspace shares metadata."""
    scratch_source["run"](SOURCE)
    system = add_system(roles)
    connect(roles, system, scratch_source["body"]())
    extract(roles, system)
    run(roles, system)
    level(roles, "metadata")
    return system


def relationship(roles: RoleClients, system: str, pair: tuple[str, str]) -> dict[str, Any]:
    return by_link(listed(roles, system, min_confidence=0))[pair]


def change_sets(roles: RoleClients) -> list[dict]:
    response = roles.client("owner").get(f"/api/v1/workspaces/{roles.workspace_id}/change-sets")
    return response.json()["items"]


def inference_jobs(roles: RoleClients) -> list[dict]:
    response = roles.client("owner").get(f"/api/v1/workspaces/{roles.workspace_id}/jobs")
    assert response.status_code == 200, response.text
    return [job for job in response.json()["items"] if job["type"] == INFER_JOB]


def find(system: str, call_id: str = "c1"):
    return tool("find_relationships", call_id, system_id=system_id(system))


def chat(roles: RoleClients, fake_llm, role: str, *replies: Reply):
    fake_llm.script(*replies)
    client = roles.client(role)
    return ask(client, roles, conversation(client, roles), "Find relationships for sales")


def told(fake_llm) -> str:
    """What the model saw last: the tool's result."""
    return [c.messages[-1].content or "" for c in fake_llm.calls if c.kind == "chat"][-1]


# -- reading -------------------------------------------------------------------------------


def test_get_relationships_lists_the_suggested_ones_at_the_metadata_level(
    roles, model, fake_llm, source
):
    status, seen = use(roles, fake_llm, "get_relationships", system_id=system_id(source))

    assert status == "ok"
    found = {(r["from"]["name"], r["to"]["name"]): r for r in payload(seen)["relationships"]}
    orders = found[ORDERS]
    assert orders["id"] == relationship(roles, source, ORDERS)["id"]
    assert orders["status"] == "suggested" and orders["confidence"] >= 0.6
    assert "signals" in orders["evidence"] and orders["from"]["link"]
    assert "Only the member accepts or rejects" in payload(seen)["note"]


# -- find_relationships --------------------------------------------------------------------


def test_the_tool_starts_the_inference_job_and_makes_no_change_set(roles, model, fake_llm):
    system = imported(roles)

    events = chat(
        roles,
        fake_llm,
        "editor",
        Reply(tool_calls=(find(system),)),
        guesses(),  # the inference job's own model call
        Reply(text="Started."),
    )

    [(_, shown)] = [e for e in events if e[0] == "tool"]
    assert shown["status"] == "ok"
    [job] = inference_jobs(roles)
    assert job["status"] == "succeeded" and job["created_by"] == str(roles.user("editor").id)
    result = told(fake_llm)
    assert '"started"' in result and job["id"] in result
    assert f"systems/{system_id(system)}/source-schema&tab=relationships" in result
    assert "Suggested" in result and "Nothing has changed" in result
    assert change_sets(roles) == []


def test_the_tool_reports_a_run_that_is_already_going(roles, model, fake_llm):
    system = imported(roles)
    queue = QueuedJobRunner()
    queue.register(INFER_JOB, lambda params, ctx: None)
    state = roles.app.state
    waiting = JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        roles.workspace_id,
        INFER_JOB,
        {"source_system_id": system_id(system)},
        title="Infer relationships",
        created_by=roles.user("editor").id,
    )

    events = chat(
        roles, fake_llm, "editor", Reply(tool_calls=(find(system),)), Reply(text="Already.")
    )

    [(_, shown)] = [e for e in events if e[0] == "tool"]
    assert shown["status"] == "ok"  # reported, not an error
    assert "already_running" in told(fake_llm) and str(waiting.id) in told(fake_llm)
    assert [job["id"] for job in inference_jobs(roles)] == [str(waiting.id)]
    assert change_sets(roles) == []


def test_a_viewer_is_not_offered_the_tool_and_cannot_start_the_job(roles, model, fake_llm):
    system = imported(roles)

    events = chat(roles, fake_llm, "viewer", Reply(tool_calls=(find(system),)), Reply(text="No."))

    [(_, shown)] = [e for e in events if e[0] == "tool"]
    assert shown["status"] == "refused"
    assert "find_relationships" not in tool_names(fake_llm)
    assert inference_jobs(roles) == []
