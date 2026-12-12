"""``GET /api/v1/version/updates``: GitHub is faked, so nothing real is reached."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

import dawam
from dawam.app import Services
from dawam.modules.web import HttpReply, NetworkError
from dawam.update_check import RELEASES_API, RELEASES_URL
from tests.web.fakes import FakeNetwork

GITHUB = RELEASES_API.split("?")[0]
CURRENT = tuple(int(part) for part in dawam.__version__.split("."))


def newer(minor: int = 1, *, major: int = 0) -> str:
    """A version above the current one: ``minor`` minors up, or ``major`` majors up."""
    if major:
        return f"{CURRENT[0] + major}.0.0"
    return f"{CURRENT[0]}.{CURRENT[1] + minor}.0"


def release(tag: str, **flags: bool) -> dict:
    return {"tag_name": tag, "draft": False, "prerelease": False, **flags}


def github(*releases: dict) -> HttpReply:
    return HttpReply(200, {}, json.dumps(list(releases)).encode())


@pytest.fixture
def network(services: Services) -> FakeNetwork:
    fake = FakeNetwork()
    services.web_network = fake
    return fake


def serve(network: FakeNetwork, *releases: dict) -> None:
    network.pages[GITHUB] = github(*releases)


def test_signed_out_users_get_401(anonymous_client):
    assert anonymous_client.get("/api/v1/version/updates").status_code == 401


def test_newer_releases_are_counted_and_the_newest_named(signed_in_client, network):
    serve(
        network,
        release(f"v{newer(3)}"),
        release(f"v{newer(1)}"),
        release(f"v{newer(2)}"),
        release(f"v{dawam.__version__}"),
    )

    body = signed_in_client.get("/api/v1/version/updates").json()

    assert body["status"] == "ok"
    assert body["current"] == dawam.__version__
    assert body["latest"] == newer(3)
    assert body["newer_count"] == 3
    assert body["includes_major"] is False
    assert body["releases_url"] == RELEASES_URL
    assert body["checked_at"]


def test_a_major_jump_is_flagged(signed_in_client, network):
    serve(network, release(f"v{newer(1)}"), release(f"v{newer(major=1)}"))

    body = signed_in_client.get("/api/v1/version/updates").json()

    assert body["newer_count"] == 2
    assert body["includes_major"] is True
    assert body["latest"] == newer(major=1)


def test_equal_and_older_versions_are_up_to_date(signed_in_client, network):
    serve(network, release(f"v{dawam.__version__}"), release("v0.0.1"))

    body = signed_in_client.get("/api/v1/version/updates").json()

    assert (body["status"], body["newer_count"], body["includes_major"]) == ("ok", 0, False)
    assert body["latest"] == dawam.__version__


def test_drafts_prereleases_and_odd_tags_are_ignored(signed_in_client, network):
    serve(
        network,
        release(f"v{newer(1)}", draft=True),
        release(f"v{newer(2)}", prerelease=True),
        release("v1.9"),
        release("1.9.0"),
        release(f"v{newer(3)}-rc1"),
        release("nightly"),
        {"tag_name": None},
        "not a release",
    )

    body = signed_in_client.get("/api/v1/version/updates").json()

    assert (body["status"], body["newer_count"]) == ("ok", 0)


def test_the_request_names_dawam_and_has_a_short_timeout(signed_in_client, network):
    serve(network)

    signed_in_client.get("/api/v1/version/updates")

    (sent,) = network.sent
    assert sent.url == RELEASES_API
    assert sent.headers["User-Agent"] == f"dawam/{dawam.__version__}"
    assert sent.timeout <= 5


def test_the_answer_is_kept_for_six_hours(signed_in_client, network, clock):
    serve(network, release(f"v{newer(1)}"))
    first = signed_in_client.get("/api/v1/version/updates").json()
    serve(network, release(f"v{newer(1)}"), release(f"v{newer(2)}"))

    clock.advance(timedelta(hours=5, minutes=59))
    saved = signed_in_client.get("/api/v1/version/updates").json()
    clock.advance(timedelta(minutes=2))
    fresh = signed_in_client.get("/api/v1/version/updates").json()

    assert first["newer_count"] == saved["newer_count"] == 1
    assert saved["checked_at"] == first["checked_at"]
    assert fresh["newer_count"] == 2
    assert len(network.sent) == 2


def test_refresh_skips_the_saved_answer(signed_in_client, network):
    serve(network, release(f"v{newer(1)}"))
    assert signed_in_client.get("/api/v1/version/updates").json()["newer_count"] == 1
    serve(network, release(f"v{newer(1)}"), release(f"v{newer(2)}"))

    body = signed_in_client.get("/api/v1/version/updates?refresh=true").json()

    assert body["newer_count"] == 2
    assert len(network.sent) == 2


@pytest.mark.parametrize(
    "reply",
    [
        NetworkError("The server did not answer in time.", timeout=True),
        NetworkError("The server could not be reached."),
        HttpReply(500, {}, b"oops"),
        HttpReply(403, {}, b'{"message": "rate limit exceeded"}'),
        HttpReply(200, {}, b"<html>captive portal</html>"),
        HttpReply(200, {}, b'{"not": "a list"}'),
    ],
)
def test_github_failing_is_unreachable_not_an_error(signed_in_client, network, reply, caplog):

    def fail(request):
        raise reply

    network.pages[GITHUB] = fail if isinstance(reply, NetworkError) else reply

    with caplog.at_level("INFO", logger="dawam.updates"):
        response = signed_in_client.get("/api/v1/version/updates")

    assert response.status_code == 200
    assert response.json() == {
        "current": dawam.__version__,
        "status": "unreachable",
        "latest": None,
        "newer_count": None,
        "includes_major": None,
        "releases_url": RELEASES_URL,
        "checked_at": None,
    }
    assert [r.levelname for r in caplog.records if r.name == "dawam.updates"] == ["INFO"]


def test_a_failure_is_not_saved(signed_in_client, network):
    assert signed_in_client.get("/api/v1/version/updates").json()["status"] == "unreachable"
    serve(network, release(f"v{newer(1)}"))

    assert signed_in_client.get("/api/v1/version/updates").json()["newer_count"] == 1
