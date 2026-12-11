"""Files the Assistant writes become Suggested files (spec stories 145, 146): ``generate_file``
suggests exporter output (DDL, XLSX) or free text for a file area, and nothing is saved until an
owner or editor accepts it. The model is the scripted fake."""

from __future__ import annotations

import io
from typing import Any

from openpyxl import load_workbook

from dawam.modules.llm import Reply
from tests.assistant import test_chat
from tests.assistant.test_source_tools import payload, use
from tests.files.test_files import error_code
from tests.files.test_markdown_pdf import needs_pdf_engine
from tests.kpis import test_kpi_links
from tests.roles import RoleClients
from tests.warehouse.test_ddl import modelled

model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # a Data Warehouse with Core and Mart tables (a fixture)
__all__ = ["model", "modelled", "warehouse"]


def base(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}"


def area_files(roles: RoleClients) -> list[dict[str, Any]]:
    response = roles.client("owner").get(f"{base(roles)}/data-warehouse/files")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def suggestions(roles: RoleClients, role: str = "owner") -> list[dict[str, Any]]:
    response = roles.client(role).get(f"{base(roles)}/files/suggestions")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def suggested_text(roles: RoleClients, suggestion: dict[str, Any], role: str = "viewer") -> str:
    response = roles.client(role).get(
        f"{base(roles)}/files/suggestions/{suggestion['id']}/download"
    )
    assert response.status_code == 200, response.text
    return response.text


def text_of(roles: RoleClients, file: dict[str, Any]) -> str:
    response = roles.client("owner").get(f"{base(roles)}/files/{file['id']}/content")
    assert response.status_code == 200, response.text
    return response.json()["content"]


def upload(roles: RoleClients, text: str = "# Notes\n\nold\n", name: str = "notes.md"):
    response = roles.client("owner").post(
        f"{base(roles)}/data-warehouse/files",
        files={"file": (name, text.encode(), "text/markdown")},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()


def suggest(roles, fake_llm, role: str = "editor", **arguments: Any):
    """Have the model call ``generate_file``; the tool call's status."""
    status, _ = use(roles, fake_llm, "generate_file", role, **arguments)
    return status


def accept(roles: RoleClients, suggestion: dict[str, Any], role: str = "editor"):
    return roles.client(role).post(f"{base(roles)}/files/suggestions/{suggestion['id']}/accept")


def reject(roles: RoleClients, suggestion: dict[str, Any], role: str = "editor"):
    return roles.client(role).delete(f"{base(roles)}/files/suggestions/{suggestion['id']}")


# -- generate_file suggests ------------------------------------------------------------------


def test_ddl_is_suggested_for_the_warehouse_through_the_exporter(roles, model, modelled, fake_llm):
    status, seen = use(roles, fake_llm, "generate_file", "editor", kind="ddl")

    assert status == "ok"
    assert payload(seen)["status"] == "suggested"
    assert area_files(roles) == []  # nothing is saved until a member accepts
    [pending] = suggestions(roles)
    assert (pending["name"], pending["action"], pending["origin"]) == (
        "ddl-data-warehouse.sql",
        "added",
        "chat",
    )
    assert pending["source"]["kind"] == "data_warehouse"
    exported = roles.client("viewer").get(f"{base(roles)}/data-warehouse/ddl").text
    assert suggested_text(roles, pending) == exported


def test_the_mapping_sheet_is_suggested_as_the_exporters_xlsx(roles, model, warehouse, fake_llm):
    assert suggest(roles, fake_llm, kind="mapping_sheet") == "ok"

    [pending] = suggestions(roles)
    data = (
        roles.client("viewer")
        .get(f"{base(roles)}/files/suggestions/{pending['id']}/download")
        .content
    )
    assert "Mapping" in load_workbook(io.BytesIO(data)).sheetnames


def test_free_text_is_suggested_for_the_warehouse_without_a_system(
    roles, model, warehouse, fake_llm
):
    # `use` takes a tool name as `name`, so the call is scripted here.
    call = test_chat.tool("generate_file", name="kpi-docs.md", content="# KPIs\n")
    fake_llm.script(Reply(tool_calls=(call,)), Reply(text="ok"))
    editor = roles.client("editor")
    events = test_chat.ask(editor, roles, test_chat.conversation(editor, roles), "Write")

    [(_, shown)] = [e for e in events if e[0] == "tool"]
    assert shown["status"] == "ok"
    [pending] = suggestions(roles)
    assert suggested_text(roles, pending) == "# KPIs\n"
    assert area_files(roles) == []


def test_text_for_a_system_is_listed_on_that_systems_page_only(roles, model, warehouse, fake_llm):
    system = test_chat.add_system(roles)
    call = test_chat.tool("generate_file", system_id=system, name="gaps.md", content="# Gaps\n")
    fake_llm.script(Reply(tool_calls=(call,)), Reply(text="ok"))
    editor = roles.client("editor")
    test_chat.ask(editor, roles, test_chat.conversation(editor, roles), "Write")

    own = editor.get(f"{base(roles)}/systems/{system}/files/suggestions").json()["items"]
    other = editor.get(f"{base(roles)}/data-warehouse/files").json()["items"]

    assert [(s["name"], s["source"]["kind"]) for s in own] == [("gaps.md", "source_system")]
    assert [s["name"] for s in suggestions(roles)] == ["gaps.md"]  # the whole-Workspace list
    assert other == []


def test_a_path_in_the_name_is_cut_to_the_file_name(roles, model, warehouse, fake_llm):
    call = test_chat.tool("generate_file", name="reports/report.md", content="x\n")
    fake_llm.script(Reply(tool_calls=(call,)), Reply(text="ok"))
    editor = roles.client("editor")
    test_chat.ask(editor, roles, test_chat.conversation(editor, roles), "Write")

    assert [s["name"] for s in suggestions(roles)] == ["report.md"]


def test_a_viewer_cannot_generate_a_file(roles, model, modelled, fake_llm):
    assert suggest(roles, fake_llm, "viewer", kind="ddl") == "refused"

    assert suggestions(roles) == []


# -- Added, Updated and Out of date ----------------------------------------------------------


def write(roles, fake_llm, text: str = "# Notes\n\nnew\n", name: str = "notes.md") -> None:
    call = test_chat.tool("generate_file", name=name, content=text)
    fake_llm.script(Reply(tool_calls=(call,)), Reply(text="ok"))
    editor = roles.client("editor")
    test_chat.ask(editor, roles, test_chat.conversation(editor, roles), "Write")


def test_a_new_name_is_added_and_an_existing_one_is_updated(roles, model, warehouse, fake_llm):
    upload(roles)
    write(roles, fake_llm, name="notes.md")
    write(roles, fake_llm, name="fresh.md")

    by_name = {s["name"]: s for s in suggestions(roles)}

    assert by_name["notes.md"]["action"] == "updated" and not by_name["notes.md"]["was_new"]
    assert by_name["notes.md"]["current_kind"] == "uploaded"
    assert by_name["fresh.md"]["action"] == "added" and by_name["fresh.md"]["was_new"]


def test_an_added_row_becomes_updated_when_its_name_is_taken_since(
    roles, model, warehouse, fake_llm
):
    write(roles, fake_llm)
    [pending] = suggestions(roles)
    assert pending["action"] == "added"

    upload(roles, "# Notes\n\nsomeone else\n")

    [pending] = suggestions(roles)
    assert pending["action"] == "updated"
    assert accept(roles, pending).status_code == 200
    assert text_of(roles, area_files(roles)[0]) == "# Notes\n\nnew\n"


def test_an_update_is_out_of_date_once_the_file_was_edited_and_can_only_be_rejected(
    roles, model, warehouse, fake_llm
):
    file = upload(roles)
    write(roles, fake_llm)
    edited = roles.client("editor").put(
        f"{base(roles)}/files/{file['id']}/content", json={"content": "# Notes\n\nmine\n"}
    )
    assert edited.status_code == 200, edited.text

    [pending] = suggestions(roles)
    assert pending["action"] == "out_of_date"
    refused = accept(roles, pending)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "suggestion_out_of_date"
    assert text_of(roles, file) == "# Notes\n\nmine\n"
    assert reject(roles, pending).status_code == 204
    assert suggestions(roles) == []


def test_an_update_is_out_of_date_once_the_file_was_deleted(roles, model, warehouse, fake_llm):
    file = upload(roles)
    write(roles, fake_llm)
    assert roles.client("editor").delete(f"{base(roles)}/files/{file['id']}").status_code == 204

    [pending] = suggestions(roles)

    assert pending["action"] == "out_of_date"
    assert accept(roles, pending).status_code == 409


# -- accept and reject -----------------------------------------------------------------------


def test_accepting_saves_a_new_file_as_ai_generated_and_makes_it_searchable(
    roles, model, warehouse, fake_llm
):
    write(roles, fake_llm, "# Notes\n\nzebracrossing\n")
    [pending] = suggestions(roles)

    accepted = accept(roles, pending)

    assert accepted.status_code == 200, accepted.text
    [saved] = area_files(roles)
    assert (saved["name"], saved["kind"]) == ("notes.md", "ai_generated")
    assert saved["updated_by"] == str(roles.user("editor").id)
    assert text_of(roles, saved) == "# Notes\n\nzebracrossing\n"
    assert suggestions(roles) == []
    found = roles.client("viewer").get(
        f"{base(roles)}/documents/search", params={"q": "zebracrossing"}
    )
    assert found.status_code == 200, found.text
    assert any(p["file_id"] == saved["id"] for p in found.json()["items"])


def test_accepting_an_update_overwrites_and_an_uploaded_file_stays_uploaded(
    roles, model, warehouse, fake_llm
):
    file = upload(roles)
    write(roles, fake_llm)
    [pending] = suggestions(roles)

    assert accept(roles, pending).status_code == 200

    [saved] = area_files(roles)
    assert (saved["id"], saved["kind"]) == (file["id"], "uploaded")
    assert text_of(roles, saved) == "# Notes\n\nnew\n"


def test_accepting_an_update_of_a_generated_file_makes_it_ai_generated(
    roles, model, modelled, fake_llm
):
    saved = roles.client("owner").post(f"{base(roles)}/data-warehouse/files/ddl")
    assert saved.status_code == 201, saved.text
    write(roles, fake_llm, "-- new ddl\n", name="ddl-data-warehouse.sql")
    [pending] = suggestions(roles)
    assert pending["action"] == "updated" and pending["current_kind"] == "generated"

    assert accept(roles, pending).status_code == 200

    [ddl] = [f for f in area_files(roles) if f["name"] == "ddl-data-warehouse.sql"]
    assert ddl["kind"] == "ai_generated"


def test_rejecting_deletes_the_row_and_saves_nothing(roles, model, warehouse, fake_llm):
    file = upload(roles)
    write(roles, fake_llm)
    [pending] = suggestions(roles)

    assert reject(roles, pending).status_code == 204

    assert suggestions(roles) == []
    assert text_of(roles, file) == "# Notes\n\nold\n"
    write(roles, fake_llm)  # nothing is remembered: the Assistant may suggest it again
    assert len(suggestions(roles)) == 1


def test_a_newer_suggestion_replaces_the_pending_one_for_the_same_file(
    roles, model, warehouse, fake_llm
):
    write(roles, fake_llm, "# Notes\n\nfirst\n")
    write(roles, fake_llm, "# Notes\n\nsecond\n")

    [pending] = suggestions(roles)

    assert suggested_text(roles, pending) == "# Notes\n\nsecond\n"


# -- who may decide --------------------------------------------------------------------------


def test_a_viewer_sees_and_downloads_suggestions_but_cannot_decide(
    roles, model, warehouse, fake_llm
):
    write(roles, fake_llm)
    [pending] = suggestions(roles, "viewer")

    assert suggested_text(roles, pending, "viewer") == "# Notes\n\nnew\n"
    assert accept(roles, pending, "viewer").status_code == 403
    assert reject(roles, pending, "viewer").status_code == 403
    assert len(suggestions(roles)) == 1 and area_files(roles) == []


def test_an_owner_can_accept_and_a_suggestion_of_another_workspace_is_not_found(
    roles, model, warehouse, fake_llm
):
    write(roles, fake_llm)
    [pending] = suggestions(roles)

    assert accept(roles, pending, "owner").status_code == 200
    assert accept(roles, pending, "owner").status_code == 404  # gone once accepted


def test_the_whole_workspace_list_carries_each_files_area(roles, model, warehouse, fake_llm):
    upload(roles)

    page = roles.client("viewer").get(f"{base(roles)}/files").json()

    [item] = page["items"]
    assert item["name"] == "notes.md" and item["kind"] == "uploaded"
    assert item["source"]["kind"] == "data_warehouse" and item["source"]["name"] == "Data Warehouse"


# -- downloading a suggestion as a PDF (spec §6.17) --------------------------------------


@needs_pdf_engine
def test_a_suggested_markdown_file_downloads_as_a_pdf(roles, model, warehouse, fake_llm):
    call = test_chat.tool("generate_file", name="kpi-docs.md", content="# KPIs\n")
    fake_llm.script(Reply(tool_calls=(call,)), Reply(text="ok"))
    editor = roles.client("editor")
    test_chat.ask(editor, roles, test_chat.conversation(editor, roles), "Write")
    [pending] = suggestions(roles)
    url = f"/api/v1/workspaces/{roles.workspace_id}/files/suggestions/{pending['id']}/download"

    as_pdf = roles.client("viewer").get(url, params={"format": "pdf"})
    original = roles.client("viewer").get(url)

    assert as_pdf.headers["content-type"] == "application/pdf"
    assert as_pdf.content.startswith(b"%PDF")
    assert "filename*=UTF-8''kpi-docs.pdf" in as_pdf.headers["content-disposition"]
    assert original.content == b"# KPIs\n"


def test_a_suggested_non_markdown_file_is_not_convertible(roles, model, modelled, fake_llm):
    status, _ = use(roles, fake_llm, "generate_file", "editor", kind="ddl")
    assert status == "ok"
    [pending] = suggestions(roles)
    url = f"/api/v1/workspaces/{roles.workspace_id}/files/suggestions/{pending['id']}/download"

    response = roles.client("viewer").get(url, params={"format": "pdf"})

    assert response.status_code == 422
    assert error_code(response) == "not_convertible"
