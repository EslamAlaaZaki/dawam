"""``GET /api/v1/version/updates``: is a newer DAWAM out? (spec §5, the user menu)

Asks GitHub for DAWAM's Releases through the web module's ``Network`` port (tests fake it, so
CI never reaches GitHub) and keeps the answer in memory for six hours; ``?refresh=true`` skips
it. Drafts, pre-releases and tags that are not ``vX.Y.Z`` are ignored. GitHub being down, slow
or answering something else is ``status: "unreachable"``, never an error: a server without
internet simply shows nothing. It lives here, not in ``dawam.platform.meta``, because it needs
a signed-in user (``dawam.platform`` may not import the modules).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

import dawam
from dawam.modules.auth import CurrentUser
from dawam.modules.web import HttpRequest, Network, NetworkError, SystemNetwork

logger = logging.getLogger("dawam.updates")

RELEASES_API = "https://api.github.com/repos/EslamAlaaZaki/dawam/releases?per_page=100"
RELEASES_URL = "https://github.com/EslamAlaaZaki/dawam/releases"
CACHE_FOR = timedelta(hours=6)
TIMEOUT_SECONDS = 3.0
MAX_BYTES = 2_000_000

router = APIRouter(tags=["meta"])

_TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
Version = tuple[int, int, int]


class UpdateInfo(BaseModel):
    current: str
    status: Literal["ok", "unreachable"]
    latest: str | None = None
    """The newest published version (the current one when none is newer); null when unreachable
    or GitHub lists no version."""
    newer_count: int | None = None
    """How many published versions are newer than ``current``; null when unreachable."""
    includes_major: bool | None = None
    """One of those has a higher major number; null when unreachable."""
    releases_url: str = RELEASES_URL
    checked_at: datetime | None = None
    """When GitHub was asked (a saved answer keeps its time); null when unreachable."""


@dataclass
class _Saved:
    versions: list[Version]
    at: datetime


def _versions(payload: Any) -> list[Version]:
    """The published ``vX.Y.Z`` Releases of GitHub's answer; ``ValueError`` if it is not a list."""
    if not isinstance(payload, list):
        raise ValueError("not a list")
    found: list[Version] = []
    for release in payload:
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            continue
        tag = release.get("tag_name")
        match = _TAG.fullmatch(tag) if isinstance(tag, str) else None
        if match:
            found.append((int(match[1]), int(match[2]), int(match[3])))
    return found


def _fetch(network: Network) -> list[Version]:
    request = HttpRequest(
        "GET",
        RELEASES_API,
        headers={
            "User-Agent": f"dawam/{dawam.__version__}",
            "Accept": "application/vnd.github+json",
        },
        timeout=TIMEOUT_SECONDS,
        max_bytes=MAX_BYTES,
        whole_exchange=True,
    )
    reply = network.send(request)
    if reply.status != 200 or reply.truncated:
        raise ValueError(f"GitHub answered {reply.status}")
    return _versions(json.loads(reply.body))


def _text(version: Version) -> str:
    return ".".join(str(part) for part in version)


def check_for_updates(request: Request, *, refresh: bool) -> UpdateInfo:
    state = request.app.state
    now = state.services.clock()
    current_text = dawam.__version__
    saved: _Saved | None = getattr(state, "update_check", None)
    if refresh or saved is None or now - saved.at >= CACHE_FOR:
        network = getattr(state.services, "web_network", None) or SystemNetwork()
        try:
            saved = _Saved(_fetch(network), now)
        except (NetworkError, ValueError) as error:  # json.JSONDecodeError is a ValueError
            logger.info("Could not check GitHub for updates: %s", error)
            return UpdateInfo(current=current_text, status="unreachable")
        state.update_check = saved
    current = tuple(int(part) for part in current_text.split("."))
    newer = [version for version in saved.versions if version > current]
    return UpdateInfo(
        current=current_text,
        status="ok",
        latest=_text(max([*saved.versions, current])),
        newer_count=len(newer),
        includes_major=any(version[0] > current[0] for version in newer),
        checked_at=saved.at,
    )


@router.get("/version/updates", operation_id="getUpdates")
def get_updates(request: Request, user: CurrentUser, refresh: bool = False) -> UpdateInfo:
    return check_for_updates(request, refresh=refresh)
