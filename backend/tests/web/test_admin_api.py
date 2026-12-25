"""The admin page's web access settings: on/off, register and test SearXNG and LangSearch,
and pick the provider of normal and of internal-only Workspaces (ADR 0008)."""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from tests.web.fakes import FakeNetwork, reply

WEB = "/api/v1/admin/web"
SEARX = "http://searx.internal:8080"
LANGSEARCH = "https://api.langsearch.com/v1/web-search"
RESULTS = {"results": [{"url": "https://example.org", "title": "t", "content": "c"}]}


@pytest.fixture
def network(services) -> FakeNetwork:
    network = FakeNetwork(
        pages={
            f"{SEARX}/search": reply(json.dumps(RESULTS), content_type="application/json"),
            LANGSEARCH: reply("{}", status=401),
        }
    )
    services.web_network = network
    return network


def register_both(client):
    assert client.put(f"{WEB}/providers/searxng", json={"base_url": SEARX}).status_code == 200
    response = client.put(f"{WEB}/providers/langsearch", json={"api_key": "sk-lang-1"})
    assert response.status_code == 200
    return response.json()


def test_web_access_is_off_with_no_providers_at_first(admin_client):
    body = admin_client.get(WEB).json()

    assert body["enabled"] is False
    assert body["providers"] == []
    assert body["normal_provider"] is None and body["internal_provider"] is None


def test_both_providers_can_be_registered_at_once_and_keys_are_never_returned(admin_client, app):
    body = register_both(admin_client)

    providers = {p["kind"]: p for p in body["providers"]}
    assert providers["searxng"]["internal"] is True
    assert providers["searxng"]["base_url"] == SEARX
    assert providers["langsearch"]["internal"] is False
    assert providers["langsearch"]["has_api_key"] is True
    assert "sk-lang-1" not in json.dumps(body)
    with app.state.engine.connect() as conn:
        sealed = conn.scalar(
            sa.text("SELECT secret_encrypted FROM web_search_providers WHERE kind='langsearch'")
        )
    assert sealed and "sk-lang-1" not in sealed


def test_langsearch_keeps_its_key_when_none_is_sent_and_needs_one_at_first(admin_client):
    first = admin_client.put(f"{WEB}/providers/langsearch", json={})
    assert first.status_code == 422 and first.json()["error"]["code"] == "api_key_required"

    admin_client.put(f"{WEB}/providers/langsearch", json={"api_key": "sk-1"})
    again = admin_client.put(f"{WEB}/providers/langsearch", json={})

    assert again.status_code == 200
    assert again.json()["providers"][0]["has_api_key"] is True


@pytest.mark.parametrize(
    "url", ["", "ftp://searx", "http://user:pw@searx", "http://searx/?q=1", "searx.internal"]
)
def test_a_bad_searxng_url_is_refused(admin_client, url):
    response = admin_client.put(f"{WEB}/providers/searxng", json={"base_url": url})

    assert response.status_code == 422


def test_each_provider_is_tested_through_the_faked_port(admin_client, network):
    register_both(admin_client)

    searx = admin_client.post(f"{WEB}/providers/searxng/test").json()
    lang = admin_client.post(f"{WEB}/providers/langsearch/test").json()

    assert searx["test_ok"] is True and searx["test_error"] is None
    assert lang["test_ok"] is False and "API key" in lang["test_error"]
    assert network.sent[0].url.startswith(f"{SEARX}/search?q=")
    assert network.sent[1].headers["Authorization"] == "Bearer sk-lang-1"


def test_searxng_with_all_engines_blocked_fails_its_test_naming_them(admin_client, network):
    register_both(admin_client)
    blocked = {"results": [], "unresponsive_engines": [["brave", "Suspended: too many requests"]]}
    network.pages[f"{SEARX}/search"] = reply(json.dumps(blocked), content_type="application/json")

    searx = admin_client.post(f"{WEB}/providers/searxng/test").json()

    assert searx["test_ok"] is False and "brave" in searx["test_error"]


def test_the_admin_turns_it_on_and_picks_a_provider_for_each_kind_of_workspace(admin_client):
    register_both(admin_client)

    response = admin_client.put(
        WEB,
        json={"enabled": True, "normal_provider": "langsearch", "internal_provider": "searxng"},
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["enabled"], body["normal_provider"], body["internal_provider"]) == (
        True,
        "langsearch",
        "searxng",
    )


def test_internal_only_workspaces_cannot_be_given_an_external_provider(admin_client):
    register_both(admin_client)

    response = admin_client.put(
        WEB, json={"enabled": True, "normal_provider": None, "internal_provider": "langsearch"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["details"]["field"] == "internal_provider"


def test_an_unregistered_provider_cannot_be_picked(admin_client):
    response = admin_client.put(WEB, json={"enabled": True, "normal_provider": "searxng"})

    assert response.status_code == 422


def test_removing_a_provider_unpicks_it(admin_client):
    register_both(admin_client)
    admin_client.put(
        WEB, json={"enabled": True, "normal_provider": "searxng", "internal_provider": "searxng"}
    )

    assert admin_client.delete(f"{WEB}/providers/searxng").status_code == 204

    body = admin_client.get(WEB).json()
    assert body["normal_provider"] is None and body["internal_provider"] is None
    assert [p["kind"] for p in body["providers"]] == ["langsearch"]


def test_members_cannot_see_or_change_web_access(signed_in_client):
    assert signed_in_client.get(WEB).status_code == 403
    assert signed_in_client.put(WEB, json={"enabled": True}).status_code == 403


CUSTOM = {
    "name": "My Search",
    "base_url": "https://example.org/search",
    "api_key": "a+b /?",
    "config": {
        "method": "GET",
        "key_name": "token",
        "key_place": "url",
        "query_field": "q",
        "results_path": "items",
        "link_path": "url",
        "title_path": "title",
        "text_path": "text",
    },
}


def test_custom_draft_redacts_echo_and_only_the_exact_tested_settings_keep_status(
    admin_client, network
):
    network.hosts["example.org"] = ["1.1.1.1"]
    item = {"url": "https://example.org", "title": "a+b /?\ud800", "text": "a%2Bb%20%2F%3F\x00"}
    network.pages[CUSTOM["base_url"]] = reply(
        json.dumps({"items": [item] * 4, "padding": "x" * 5000})
    )
    draft = admin_client.post(f"{WEB}/providers/test", json={"kind": "custom", **CUSTOM})
    assert draft.status_code == 200
    assert "a+b /?" not in draft.text and "a%2Bb" not in draft.text
    assert len(draft.json()["results"]) == 3 and len(draft.json()["answer"]) == 4000
    assert draft.json()["results"][0]["title"] == "[redacted]\ufffd"
    assert draft.json()["results"][0]["snippet"] == "[redacted]\ufffd"
    assert not admin_client.get(WEB).json()["providers"]
    body = {**CUSTOM, "test_token": draft.json()["test_token"]}
    saved = admin_client.post(f"{WEB}/providers", json=body).json()["providers"][0]
    assert saved["test_ok"] and saved["has_api_key"] and saved["kind"].startswith("custom-")
    assert "a+b /?" not in json.dumps(saved)
    for change in [{"name": "Other"}, {"api_key": "changed"}, {"test_token": "forged"}]:
        providers = admin_client.post(f"{WEB}/providers", json={**body, **change}).json()[
            "providers"
        ]
        assert sum(p["test_ok"] is True for p in providers) == 1


@pytest.mark.parametrize(
    "url", ["https://other.org", "https://example.org:444", "http://example.org"]
)
def test_key_cannot_move_origins_even_in_a_draft(admin_client, network, url):
    saved = admin_client.post(f"{WEB}/providers", json=CUSTOM).json()["providers"][0]
    kind = saved["kind"]
    body = {**CUSTOM, "base_url": url, "internal": True}
    del body["api_key"]
    assert admin_client.put(f"{WEB}/providers/{kind}", json=body).status_code == 422
    assert (
        admin_client.post(f"{WEB}/providers/test", json={"kind": kind, **body}).status_code == 422
    )
    assert not network.sent
    body["base_url"] = "https://EXAMPLE.org:443/new"
    assert admin_client.put(f"{WEB}/providers/{kind}", json=body).status_code == 200


def test_order_legacy_update_promotion_and_externalization(admin_client):
    register_both(admin_client)
    custom = {**CUSTOM, "internal": True}
    kind = next(
        p["kind"]
        for p in admin_client.post(f"{WEB}/providers", json=custom).json()["providers"]
        if p["label"] == "My Search"
    )
    body = {
        "enabled": True,
        "normal_provider": "langsearch",
        "internal_provider": kind,
        "normal_backups": [kind, "searxng"],
        "internal_backups": ["searxng"],
    }
    assert (
        admin_client.put(WEB, json={**body, "internal_backups": ["langsearch"]}).status_code == 422
    )
    assert admin_client.put(WEB, json=body).status_code == 200
    legacy = {"enabled": True, "normal_provider": kind, "internal_provider": kind}
    saved = admin_client.put(WEB, json=legacy).json()
    assert saved["normal_backups"] == saved["internal_backups"] == ["searxng"]
    changed = admin_client.put(f"{WEB}/providers/{kind}", json=CUSTOM).json()
    assert changed["internal_provider"] == "searxng" and changed["internal_backups"] == []
    assert changed["normal_provider"] == kind
    assert admin_client.delete(f"{WEB}/providers/{kind}").status_code == 204
    assert admin_client.get(WEB).json()["normal_provider"] == "searxng"


def test_preset_draft_only_shows_the_redacted_answer_on_failure(admin_client, network):
    url = "https://api.search.brave.com/res/v1/web/search"
    network.hosts["api.search.brave.com"] = ["1.1.1.1"]
    body = {"kind": "brave", "api_key": "a+b"}
    error = {"code": "SUBSCRIPTION_TOKEN_INVALID", "echo": "a+b a%2Bb", "padding": "x" * 5000}
    network.pages[url] = reply(json.dumps({"error": error}), status=422)
    failed = admin_client.post(f"{WEB}/providers/test", json=body).json()
    assert failed["error"] == "Brave answered with HTTP 422. Check the API key and the settings."
    assert "SUBSCRIPTION_TOKEN_INVALID" in failed["answer"] and len(failed["answer"]) == 4000
    assert "a+b" not in failed["answer"] and "a%2Bb" not in failed["answer"]

    network.pages[url] = reply('{"web":{"results":[]}}')
    passed = admin_client.post(f"{WEB}/providers/test", json=body).json()
    assert passed["error"] is None and passed["answer"] is None


def test_presets_cannot_be_made_internal_and_custom_limit_is_enforced(admin_client):
    body = admin_client.put(f"{WEB}/providers/brave", json={**CUSTOM, "internal": True}).json()
    assert not body["providers"][0]["internal"]
    assert body["providers"][0]["base_url"].startswith("https://api.search.brave.com/")
    for _ in range(20):
        assert admin_client.post(f"{WEB}/providers", json=CUSTOM).status_code == 200
    assert admin_client.post(f"{WEB}/providers", json=CUSTOM).status_code == 422


def test_searxng_warning_with_partial_results(admin_client, network):
    register_both(admin_client)
    network.pages[f"{SEARX}/search"] = reply(
        json.dumps(
            {
                **RESULTS,
                "unresponsive_engines": [["brave", "too many requests"], ["duckduckgo", "CAPTCHA"]],
            }
        )
    )
    result = admin_client.post(f"{WEB}/providers/searxng/test").json()
    assert result["test_ok"] and result["test_warning"] == (
        "2 search engines are blocked: brave (too many requests), duckduckgo (CAPTCHA). "
        "Results may be fewer."
    )


def test_failed_draft_and_saved_test_keep_echoed_keys_out_of_diagnostics(admin_client, network):
    network.hosts["example.org"] = ["1.1.1.1"]
    network.pages[CUSTOM["base_url"]] = reply('{"a%2Bb%20%2F%3F":{"a+b /?":[]}}')
    draft = admin_client.post(f"{WEB}/providers/test", json={"kind": "custom", **CUSTOM})
    assert draft.json()["error"].startswith("My Search: No list of results at `items`.")
    assert "a+b /?" not in draft.text and "a%2Bb" not in draft.text
    body = {**CUSTOM, "test_token": draft.json()["test_token"]}
    saved = admin_client.post(f"{WEB}/providers", json=body).json()["providers"][0]
    assert saved["test_ok"] is False and saved["test_error"] == draft.json()["error"]
    tested = admin_client.post(f"{WEB}/providers/{saved['kind']}/test")
    assert tested.json()["test_ok"] is False
    assert "a+b /?" not in tested.text and "a%2Bb" not in tested.text


READERS = f"{WEB}/readers"
SAMPLE = "https://www.postgresql.org/support/versioning/"


def test_reader_orders_are_independent_of_switch_and_search(admin_client):
    body = register_both(admin_client)
    assert [p["kind"] for p in body["readers"]] == ["builtin", "jina"]
    assert body["normal_readers"] == ["builtin", "jina"] and body["internal_readers"] == ["builtin"]
    assert admin_client.put(WEB, json={"internal_readers": ["jina"]}).status_code == 422
    assert admin_client.put(WEB, json={"normal_readers": ["missing"]}).status_code == 422
    assert admin_client.delete(f"{READERS}/builtin").status_code == 422
    admin_client.put(WEB, json={"normal_provider": "langsearch", "normal_backups": ["searxng"]})
    admin_client.put(WEB, json={"normal_readers": ["jina"], "internal_readers": []})
    body = admin_client.put(WEB, json={"enabled": True}).json()
    assert body["normal_provider"] == "langsearch" and body["normal_backups"] == ["searxng"]
    assert body["normal_readers"] == ["jina"] and body["internal_readers"] == []
    assert admin_client.delete(f"{READERS}/jina").status_code == 204
    assert admin_client.get(WEB).json()["normal_readers"] == []


def test_reader_draft_receipt_origin_and_redaction(admin_client, network):
    network.hosts.update({"www.postgresql.org": ["8.8.8.8"], "reader.example": ["1.1.1.1"]})
    network.pages["https://reader.example/" + SAMPLE] = reply("A fake-key page")
    fields = {
        "name": "Reader",
        "base_url": "https://reader.example/{url}",
        "api_key": "fake-key",
        "config": {"method": "GET", "key_name": "X-Key", "format": "text"},
    }
    draft = admin_client.post(f"{READERS}/test", json={"kind": "custom", **fields}).json()
    assert draft["results"][0]["url"] == SAMPLE and "fake-key" not in str(draft)
    assert draft["answer"] == "A [redacted] page"
    saved = admin_client.post(READERS, json={**fields, "test_token": draft["test_token"]}).json()
    item = next(r for r in saved["readers"] if r["label"] == "Reader")
    assert item["test_ok"] and item["has_api_key"] and "fake-key" not in str(item)
    kind = item["kind"]
    del fields["api_key"]
    assert admin_client.post(f"{READERS}/{kind}/test").json()["results"] == draft["results"]
    fields["base_url"] = "https://reader.example:443/other/{url}"
    edited = admin_client.put(
        f"{READERS}/{kind}", json={**fields, "test_token": draft["test_token"]}
    ).json()
    assert next(r for r in edited["readers"] if r["kind"] == kind)["test_ok"] is None
    fields["base_url"] = "https://reader.example:8443/{url}"
    assert admin_client.put(f"{READERS}/{kind}", json=fields).status_code == 422
    assert admin_client.post(f"{READERS}/test", json={**fields, "kind": kind}).status_code == 422
    assert len(network.sent) == 2


def test_saving_visible_orders_preserves_the_hidden_deployment_reader(
    admin_client, settings, monkeypatch
):
    monkeypatch.setattr(settings, "crawl4ai_url", None)
    response = admin_client.put(
        WEB, json={"normal_readers": ["jina", "builtin"], "internal_readers": ["builtin"]}
    )
    assert response.status_code == 200
    assert response.json()["normal_readers"] == ["jina", "builtin"]

    monkeypatch.setattr(settings, "crawl4ai_url", "http://browser")
    body = admin_client.get(WEB).json()
    assert body["normal_readers"] == ["jina", "crawl4ai", "builtin"]
    assert body["internal_readers"] == ["builtin", "crawl4ai"]

    assert admin_client.delete(f"{READERS}/crawl4ai").status_code == 204
    body = admin_client.put(
        WEB, json={"normal_readers": ["builtin", "jina"], "internal_readers": ["builtin"]}
    ).json()
    assert body["normal_readers"] == ["builtin", "jina"]
    assert body["internal_readers"] == ["builtin"]


def test_deployment_defaults_never_follow_an_admin_url(
    admin_client, network, settings, monkeypatch
):
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "crawl4ai_url", "http://browser")
    monkeypatch.setattr(settings, "crawl4ai_api_token", SecretStr("browser-token"))
    monkeypatch.setattr(settings, "jina_api_key", SecretStr("jina-token"))
    network.hosts["www.postgresql.org"] = ["8.8.8.8"]
    body = admin_client.get(WEB).json()
    assert "browser-token" not in str(body) and "jina-token" not in str(body)
    _, browser, jina = body["readers"]
    assert browser["url_from_env"] and browser["key_from_env"] and jina["key_from_env"]
    admin_client.post(f"{READERS}/crawl4ai/test")
    assert network.sent[-1].headers["Authorization"] == "Bearer browser-token"
    for url in ["http://other", "http://browser"]:
        admin_client.post(f"{READERS}/test", json={"kind": "crawl4ai", "base_url": url})
        assert (
            network.sent[-1].url == url + "/crawl"
            and "Authorization" not in network.sent[-1].headers
        )
    for kind in ("crawl4ai", "jina"):
        assert admin_client.delete(f"{READERS}/{kind}").status_code == 204
    assert len(admin_client.get(WEB).json()["readers"]) == 1
