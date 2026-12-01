"""Finding a Workspace's files by path across every file area: the list a member picks
files from to @mention them to the assistant (#659)."""

from __future__ import annotations

from tests.files.test_file_areas import dw_upload, set_up_warehouse
from tests.files.test_files import PNG, other_workspace, system, upload
from tests.roles import RoleClients


def find(roles: RoleClients, q: str = "", *, as_role="viewer", workspace_id=None, **params):
    return roles.client(as_role).get(
        f"/api/v1/workspaces/{workspace_id or roles.workspace_id}/files/search",
        params={"q": q, **params},
    )


def uploaded(response) -> str:
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_files_of_every_area_are_found_by_path_with_their_source(roles: RoleClients):
    sid = system(roles)
    set_up_warehouse(roles)
    design = uploaded(upload(roles, sid, "Ledger design.md", b"# Ledger\nBooked daily."))
    ddl = uploaded(dw_upload(roles, "ledger.sql", b"CREATE TABLE ledger (id int);"))
    uploaded(upload(roles, sid, "notes.md", b"unrelated"))

    response = find(roles, "LEDGER")

    assert response.status_code == 200, response.text
    items = {i["id"]: i for i in response.json()["items"]}
    assert set(items) == {design, ddl}
    assert items[design]["path"] == "Ledger design.md"
    assert items[design]["source"] == {"kind": "source_system", "id": sid, "name": "Core"}
    assert items[design]["mime"] == "text/markdown"
    assert items[design]["index_status"] == "indexed"
    assert items[design]["mentionable"] is True
    assert items[ddl]["source"]["kind"] == "data_warehouse"
    assert items[ddl]["source"]["name"] == "Data Warehouse"


def test_a_file_without_text_is_listed_but_not_mentionable(roles: RoleClients):
    sid = system(roles)
    image = uploaded(upload(roles, sid, "erd.png", PNG))

    [item] = find(roles, "erd").json()["items"]

    assert item["id"] == image and item["mentionable"] is False


def test_an_empty_query_lists_files_by_path_up_to_the_limit(roles: RoleClients):
    sid = system(roles)
    for name in ("c.md", "a.md", "b.md"):
        uploaded(upload(roles, sid, name, b"text"))

    items = find(roles, limit=2).json()["items"]

    assert [i["path"] for i in items] == ["a.md", "b.md"]


def test_like_wildcards_in_the_query_match_literally(roles: RoleClients):
    sid = system(roles)
    uploaded(upload(roles, sid, "100%_done.md", b"text"))
    uploaded(upload(roles, sid, "1000 done.md", b"text"))

    assert [i["path"] for i in find(roles, "0%_").json()["items"]] == ["100%_done.md"]


def test_only_members_find_files_and_never_another_workspaces(roles: RoleClients):
    sid = system(roles)
    uploaded(upload(roles, sid, "sad.md", b"secret"))
    other = other_workspace(roles)

    assert find(roles, as_role="non_member").status_code == 404
    assert find(roles, as_role="anonymous").status_code == 401
    mine = find(roles, as_role="non_member", workspace_id=other["id"])
    assert mine.status_code == 200 and mine.json()["items"] == []
