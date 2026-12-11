"""Reading the Audit page as an owner, for tests that check what a change wrote."""

from __future__ import annotations

from typing import Any

from tests.roles import RoleClients


def listed(roles: RoleClients, **params: Any) -> list[dict[str, Any]]:
    """The Workspace's Audit page entries, newest first (``params``: its filters)."""
    response = roles.client("owner").get(
        f"/api/v1/workspaces/{roles.workspace_id}/audit", params={"limit": 100, **params}
    )
    assert response.status_code == 200, response.text
    return response.json()["items"]


def summary(entry: dict[str, Any]) -> tuple[Any, ...]:
    """What an entry says at a glance: kind, object type, name, who and how."""
    return (
        entry["action"],
        entry["entity_type"],
        entry["object_name"],
        entry["actor_name"],
        entry["via"],
    )
