"""The gaps & enhancements report (spec story 71): a Markdown file the assistant suggests for a
Source System's Documents. Text is redacted before it is suggested; regenerating replaces the
pending suggestion, and the file changes only once a member accepts it."""

from __future__ import annotations

from typing import Any

from dawam.modules.llm import Reply
from tests.assistant import test_chat
from tests.assistant.test_chat import add_system, ask, conversation, tool

model = test_chat.model  # the fixture that registers and assigns the assistant's model

REPORT = "# Gaps\n\n- `orders` has no primary key.\n"


def files(roles, system: str) -> list[dict[str, Any]]:
    response = roles.client("owner").get(
        f"/api/v1/workspaces/{roles.workspace_id}/systems/{system}/files"
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


def suggestions(roles, system: str) -> list[dict[str, Any]]:
    response = roles.client("owner").get(
        f"/api/v1/workspaces/{roles.workspace_id}/systems/{system}/files/suggestions"
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


def content(roles, suggestion: dict[str, Any]) -> str:
    response = roles.client("owner").get(
        f"/api/v1/workspaces/{roles.workspace_id}/files/suggestions/{suggestion['id']}/download"
    )
    assert response.status_code == 200, response.text
    return response.text


def run(roles, fake_llm, system: str, **arguments: Any) -> str:
    """Ask for one ``generate_file`` call; the tool result the model was shown."""
    call = tool("generate_file", system_id=system, name="gaps-report.md", **arguments)
    fake_llm.script(Reply(tool_calls=(call,)), Reply(text="done"))
    owner = roles.client("owner")
    ask(owner, roles, conversation(owner, roles), "Write the gaps report")
    return fake_llm.calls[-1].messages[-1].content or ""


def test_the_report_is_suggested_for_the_systems_documents(roles, model, fake_llm):
    system = add_system(roles)

    shown = run(roles, fake_llm, system, content=REPORT)

    [pending] = suggestions(roles, system)
    assert (pending["name"], pending["action"]) == ("gaps-report.md", "added")
    assert content(roles, pending) == REPORT
    assert files(roles, system) == []  # nothing is saved before a member accepts it
    assert "Documents > Suggested" in shown and f"systems/{system}/documents" in shown


def test_text_is_redacted_with_the_validators_before_suggesting(roles, model, fake_llm):
    system = add_system(roles)

    run(roles, fake_llm, system, content="Contact ali.hassan@example.com about gaps.\n")

    [pending] = suggestions(roles, system)
    text = content(roles, pending)
    assert "ali.hassan@example.com" not in text and "[redacted: " in text


def test_accepting_the_report_saves_it_as_ai_generated(roles, model, fake_llm):
    system = add_system(roles)
    run(roles, fake_llm, system, content=REPORT)
    [pending] = suggestions(roles, system)

    accepted = roles.client("owner").post(
        f"/api/v1/workspaces/{roles.workspace_id}/files/suggestions/{pending['id']}/accept"
    )

    assert accepted.status_code == 200, accepted.text
    [saved] = files(roles, system)
    assert (saved["name"], saved["kind"]) == ("gaps-report.md", "ai_generated")


def test_regenerating_replaces_the_pending_report_and_leaves_the_saved_one(roles, model, fake_llm):
    system = add_system(roles)
    run(roles, fake_llm, system, content=REPORT)
    [first] = suggestions(roles, system)
    roles.client("owner").post(
        f"/api/v1/workspaces/{roles.workspace_id}/files/suggestions/{first['id']}/accept"
    )
    newer = REPORT + "- `items` is undocumented.\n"

    run(roles, fake_llm, system, content=newer)
    run(roles, fake_llm, system, content=newer + "- more\n")

    [pending] = suggestions(roles, system)
    assert pending["action"] == "updated"
    assert content(roles, pending) == newer + "- more\n"
    [saved] = files(roles, system)
    assert saved["name"] == "gaps-report.md"


def test_the_existing_report_is_found_behind_a_full_page_of_files(roles, model, fake_llm):
    system = add_system(roles)
    url = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system}/files"
    for i in range(55):
        sent = roles.client("owner").post(url, files={"file": (f"a{i:02}.md", b"x", "text/plain")})
        assert sent.status_code in (200, 201), sent.text
    upload = roles.client("owner").post(
        url, files={"file": ("gaps-report.md", REPORT.encode(), "text/markdown")}
    )
    assert upload.status_code in (200, 201), upload.text

    run(roles, fake_llm, system, content="changed\n")

    [pending] = suggestions(roles, system)
    assert pending["action"] == "updated"
