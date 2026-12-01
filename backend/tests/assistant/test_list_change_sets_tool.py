"""The assistant's list_change_sets tool: proposals and their review status, read-only."""

from __future__ import annotations

import uuid

import pytest

from tests.assistant import test_chat
from tests.assistant.test_source_tools import payload, use
from tests.changesets.test_change_sets import Widgets, engine, item, propose
from tests.roles import RoleClients

model = test_chat.model  # the assistant's model (a fixture)


@pytest.fixture
def widgets(roles: RoleClients) -> Widgets:
    handler = Widgets()
    roles.app.state.change_set_handlers.register(handler)
    return handler


def test_whats_pending_is_one_call_with_counts_and_an_open_hint(
    roles: RoleClients, widgets: Widgets, model, fake_llm
):
    pending = propose(roles, [item("a", widgets.make()), item("b", widgets.make())])
    old = propose(roles, [item("a", widgets.make())], scope={"kind": "other"})
    engine(roles).reject(roles.user("editor"), roles.workspace_id, old.change_set.id)

    status, seen = use(roles, fake_llm, "list_change_sets", status="pending")

    assert status == "ok"
    [row] = payload(seen)["change_sets"]
    assert row["id"] == str(pending.change_set.id) and row["title"] == "Tidy the widgets"
    assert row["origin"] == "ai" and row["item_counts"] == {"pending": 2}
    assert row["open"] == {"tool": "list_change_sets", "id": str(pending.change_set.id)}
    rejected = payload(use(roles, fake_llm, "list_change_sets", status="rejected")[1])
    assert [r["id"] for r in rejected["change_sets"]] == [str(old.change_set.id)]
    other = payload(use(roles, fake_llm, "list_change_sets", scope="other")[1])
    assert [r["id"] for r in other["change_sets"]] == [str(old.change_set.id)]
    assert payload(use(roles, fake_llm, "list_change_sets", origin="sync")[1]) == {
        "change_sets": []
    }
    later = use(roles, fake_llm, "list_change_sets", since="2999-01-01T00:00:00")[1]
    assert payload(later) == {"change_sets": []}


def test_the_detail_and_with_items_show_before_after_redacted_and_capped(
    roles: RoleClients, widgets: Widgets, model, fake_llm
):
    target = widgets.make()
    proposed = propose(
        roles,
        [item("a", target, color="mail jane.doe@example.com", note="x" * 5000)],
    )
    cs = str(proposed.change_set.id)

    detail = payload(use(roles, fake_llm, "list_change_sets", id=cs)[1])
    [shown] = detail["items"]
    assert shown["name"] == "widget a" and shown["operation"] == "update"
    assert shown["object_type"] == "widget" and shown["status"] == "pending"
    assert shown["required_role"] == "editor" and shown["is_conflict"] is False
    assert "before" in shown
    assert "jane.doe@example.com" not in str(shown["after"])
    assert len(shown["after"]["note"]) < 400 and "5000 characters" in shown["after"]["note"]

    listed = payload(use(roles, fake_llm, "list_change_sets", with_items=True)[1])
    assert [i["name"] for i in listed["change_sets"][0]["items"]] == ["widget a"]

    missing = use(roles, fake_llm, "list_change_sets", id=str(uuid.uuid4()))
    assert missing[0] == "error"


def test_a_private_conversations_change_sets_are_hidden_like_in_the_api(
    roles: RoleClients, widgets: Widgets, model, fake_llm
):
    base = f"/api/v1/workspaces/{roles.workspace_id}"
    conversation = roles.client("owner").post(f"{base}/assistant/conversations", json={}).json()
    roles.client("editor")
    private = engine(roles).propose(
        roles.user("owner"),
        roles.workspace_id,
        origin="ai",
        scope={"k": 1},
        title="Private",
        items=[item("a", widgets.make())],
        conversation_id=uuid.UUID(conversation["id"]),
    )

    def seen_by(role: str) -> set[str]:
        rows = payload(use(roles, fake_llm, "list_change_sets", role)[1])["change_sets"]
        return {r["id"] for r in rows}

    assert seen_by("owner") == {str(private.change_set.id)}
    assert seen_by("editor") == set()
    assert use(roles, fake_llm, "list_change_sets", "editor", id=str(private.change_set.id))[0] == (
        "error"
    )


def test_find_tools_surfaces_it_for_pending_proposals():
    from dawam.modules.assistant.internal.agent import search_tools
    from dawam.modules.assistant.internal.tools import BASE_TOOLS, TOOLS

    hidden = [t for t in TOOLS if t.name not in BASE_TOOLS]
    for query in ("what proposals are pending review", "which change sets are pending"):
        assert "list_change_sets" in [t.name for t in search_tools(query, hidden)]
    assert "list_change_sets" not in BASE_TOOLS
