"""The search providers behind the port (faked network), and value stripping from queries."""

from __future__ import annotations

import json

import pytest

from dawam.modules.web import (
    PRESETS,
    GenericSearch,
    LangSearch,
    NetworkError,
    SearchConfig,
    SearchError,
    Searxng,
    strip_values,
)
from tests.web.fakes import FakeNetwork, reply

SEARXNG = {
    "query": "kimball scd type 2",
    "results": [
        {"url": "https://example.org/scd", "title": "SCD type 2", "content": "History rows."},
        {"url": "https://example.org/b", "title": "B", "content": ""},
        {"url": "javascript:alert(1)", "title": "bad", "content": "dropped"},
    ],
}

LANGSEARCH = {
    "code": 200,
    "msg": None,
    "data": {
        "webPages": {
            "value": [
                {
                    "name": "IFRS 9",
                    "url": "https://ifrs.org/9",
                    "snippet": "Financial instruments.",
                    "summary": "IFRS 9 covers classification and impairment.",
                }
            ]
        }
    },
}


def test_searxng_is_asked_for_json_at_its_search_path():
    network = FakeNetwork(
        pages={
            "http://searx.internal:8080/search": reply(
                json.dumps(SEARXNG), content_type="application/json"
            )
        }
    )

    results = Searxng("http://searx.internal:8080", network).search("kimball scd type 2", limit=5)

    sent = network.sent[0]
    assert sent.method == "GET"
    assert sent.url == "http://searx.internal:8080/search?q=kimball+scd+type+2&format=json"
    assert [(r.title, r.url, r.snippet) for r in results] == [
        ("SCD type 2", "https://example.org/scd", "History rows."),
        ("B", "https://example.org/b", ""),
    ]


def test_searxng_without_json_output_says_how_to_turn_it_on():
    network = FakeNetwork(pages={"http://searx.internal/search": reply("Forbidden", status=403)})

    with pytest.raises(SearchError) as caught:
        Searxng("http://searx.internal", network).search("x", limit=5)

    assert "format" in str(caught.value) and "json" in str(caught.value)


def test_langsearch_is_called_with_the_bearer_key():
    network = FakeNetwork(
        pages={
            "https://api.langsearch.com/v1/web-search": reply(
                json.dumps(LANGSEARCH), content_type="application/json"
            )
        }
    )

    results = LangSearch("sk-test", network).search("ifrs 9 impairment", limit=3)

    sent = network.sent[0]
    assert sent.method == "POST"
    assert sent.headers["Authorization"] == "Bearer sk-test"
    assert json.loads(sent.body) == {
        "query": "ifrs 9 impairment",
        "count": 3,
        "summary": True,
        "freshness": "noLimit",
    }
    assert [(r.title, r.url, r.snippet) for r in results] == [
        ("IFRS 9", "https://ifrs.org/9", "IFRS 9 covers classification and impairment."),
    ]


@pytest.mark.parametrize("kind", ["searxng", "langsearch", "custom"])
def test_search_cleans_strings_in_decoded_results_and_draft_previews(kind):
    result = {"url": "https://example.org", "title": "雪\ud800", "text": "Read\x00 me"}
    preview = []
    network = FakeNetwork(hosts={"example.org": ["8.8.8.8"]})
    if kind == "searxng":
        network.pages["http://searx.internal/search"] = reply(
            json.dumps({"results": [{**result, "content": result["text"]}]})
        )
        provider = Searxng("http://searx.internal", network)
    elif kind == "langsearch":
        hit = {**result, "name": result["title"], "snippet": result["text"]}
        network.pages["https://api.langsearch.com/v1/web-search"] = reply(
            json.dumps({"code": 200, "data": {"webPages": {"value": [hit]}}})
        )
        provider = LangSearch("sample", network)
    else:
        network.pages["https://example.org"] = reply(json.dumps({"items": [result]}))
        provider = GenericSearch(
            "https://example.org",
            custom(network).config,
            "sample",
            network,
            internal=False,
            preview=preview,
        )

    [hit] = provider.search("test", limit=1)

    assert hit.title == "雪\ufffd"
    assert hit.snippet == "Read\ufffd me"
    if kind == "custom":
        assert json.loads(preview[0])["items"][0]["title"] == hit.title


@pytest.mark.parametrize("data", [{}, {"webPages": None}, {"webPages": {"value": None}}])
def test_langsearch_without_pages_is_an_empty_result(data):
    network = FakeNetwork(pages={"https://example.org": reply(json.dumps({"data": data}))})
    assert LangSearch("key", network, "https://example.org").search("test", limit=3) == []


@pytest.mark.parametrize("body", [{}, {"data": None}, {"data": []}, {"data": {"webPages": 1}}])
def test_langsearch_rejects_malformed_answers(body):
    network = FakeNetwork(pages={"https://example.org": reply(json.dumps(body))})
    with pytest.raises(SearchError, match="LangSearch"):
        LangSearch("key", network, "https://example.org").search("test", limit=3)


def test_a_rejected_langsearch_key_is_a_search_error_without_the_key():
    network = FakeNetwork(
        pages={"https://api.langsearch.com/v1/web-search": reply("{}", status=401)}
    )

    with pytest.raises(SearchError) as caught:
        LangSearch("sk-secret", network).search("x", limit=3)

    assert "key" in str(caught.value) and "sk-secret" not in str(caught.value)


def test_an_unreachable_provider_is_a_search_error():
    with pytest.raises(SearchError):
        Searxng("http://searx.internal", FakeNetwork()).search("x", limit=3)


BLOCKED = [["brave", "Suspended: too many requests"], ["duckduckgo", "CAPTCHA"]]


def searx_answering(body: dict) -> Searxng:
    page = reply(json.dumps(body), content_type="application/json")
    network = FakeNetwork(pages={"http://searx.internal/search": page})
    return Searxng("http://searx.internal", network)


def test_no_results_with_blocked_engines_is_a_search_error_naming_them():
    searx = searx_answering({"results": [], "unresponsive_engines": BLOCKED})

    with pytest.raises(SearchError) as caught:
        searx.search("x", limit=3)

    message = str(caught.value)
    assert "brave (Suspended: too many requests)" in message and "duckduckgo (CAPTCHA)" in message


def test_no_results_without_blocked_engines_is_an_empty_result():
    assert searx_answering({"results": [], "unresponsive_engines": []}).search("x", limit=3) == []
    assert searx_answering({"results": []}).search("x", limit=3) == []


def test_results_from_some_engines_are_kept_while_others_fail():
    body = {**SEARXNG, "unresponsive_engines": BLOCKED}

    assert len(searx_answering(body).search("x", limit=5)) == 2


@pytest.mark.parametrize("junk", ["brave", {"a": 1}, [None, 3, []], 7])
def test_a_malformed_unresponsive_list_is_not_a_failure(junk):
    assert searx_answering({"results": [], "unresponsive_engines": junk}).search("x", limit=3) == []


def test_a_bare_engine_name_in_the_list_still_counts_as_blocked():
    searx = searx_answering({"results": [], "unresponsive_engines": [["brave"], "bing", [1, 2]]})

    with pytest.raises(SearchError, match="brave"):
        searx.search("x", limit=3)


@pytest.mark.parametrize(
    ("query", "sent"),
    [
        ("kimball slowly changing dimension", "kimball slowly changing dimension"),
        ("customer status 'GOLD_PLUS' meaning", "customer status meaning"),
        ('loan "Ahmed Al-Harbi" default rate', "loan default rate"),
        ("account 4111111111111111 card bin", "account card bin"),
        ("contact ahmed@bank.example churn", "contact churn"),
        ("iban SA0380000000608010167519 format", "iban format"),
        ("balance 1,250,000.75 threshold", "balance threshold"),
        ("customer 1029384756 segment", "customer segment"),
        ("transactions on 2024-03-15 cutoff", "transactions on cutoff"),
        ("SQL Server 2019 ISO 20022 IFRS 9", "SQL Server 2019 ISO 20022 IFRS 9"),
        ("call +20 100 123 4567 about churn", "call about churn"),
        ("branch 020-100-123-4567 hours", "branch hours"),
        ("IFRS 9 staging", "IFRS 9 staging"),
        ("SQL Server 2019 dialect", "SQL Server 2019 dialect"),
    ],
)
def test_sample_values_are_stripped_from_a_query(query, sent):
    assert strip_values(query) == sent


def test_generic_get_pins_address_and_encodes_the_key():

    url = "https://example.org/search"
    network = FakeNetwork(
        hosts={"example.org": ["8.8.8.8"]},
        pages={
            url: reply(
                '{"data":{"items":[{"page":{"link":"https://example.org"},"title":"A","text":["a","b"]}]}}'
            )
        },
    )
    config = SearchConfig(
        method="GET",
        key_place="url",
        key_name="token",
        query_field="q",
        count_field="n",
        results_path="data.items",
        link_path="page.link",
        title_path="title",
        text_path="text",
    )
    provider = GenericSearch(url, config, "a+b /?", network, internal=False)
    assert provider.search("a b", limit=1)[0].snippet == "a b"
    sent = network.sent[0]
    assert sent.address == "8.8.8.8" and sent.whole_exchange and 0 < sent.timeout <= 8
    assert sent.url == url + "?q=a%20b&n=1&token=a%2Bb%20%2F%3F"
    assert "a%2B" not in repr(sent)


@pytest.mark.parametrize(
    ("kind", "answer", "header", "key", "fields"),
    [
        (
            "brave",
            {"web": {"results": [{"url": "https://a", "title": "A", "description": "a b"}]}},
            "X-Subscription-Token",
            "fake",
            None,
        ),
        (
            "exa",
            {"results": [{"url": "https://a", "title": "A", "highlights": ["a", "b"]}]},
            "x-api-key",
            "fake",
            {"query": "test", "numResults": 2, "type": "lite", "contents": {"highlights": True}},
        ),
        (
            "perplexity",
            {"results": [{"url": "https://a", "title": "A", "snippet": "a b"}]},
            "Authorization",
            "Bearer fake",
            {"query": "test", "max_results": 2, "search_type": "fast"},
        ),
        (
            "parallel",
            {"results": [{"url": "https://a", "title": "A", "excerpts": ["a", "b"]}]},
            "x-api-key",
            "fake",
            {"search_queries": ["test"], "mode": "fast"},
        ),
        (
            "serper",
            {"organic": [{"link": "https://a", "title": "A", "snippet": "a b"}]},
            "X-API-KEY",
            "fake",
            {"q": "test", "num": 2},
        ),
    ],
)
def test_presets(kind, answer, header, key, fields):
    from urllib.parse import urlsplit

    preset = PRESETS[kind]
    url = preset.base_url
    network = FakeNetwork({urlsplit(url).hostname: ["1.1.1.1"]}, {url: reply(json.dumps(answer))})
    results = GenericSearch(url, preset.config, "fake", network, internal=False).search(
        "test", limit=2
    )
    assert [(r.url, r.title, r.snippet) for r in results] == [("https://a", "A", "a b")]
    sent = network.sent[0]
    assert sent.headers[header] == key
    if fields is None:
        assert sent.method == "GET" and sent.url.endswith("?q=test&count=2")
    else:
        assert sent.method == "POST" and json.loads(sent.body) == fields


def custom(network, *, internal=False, **fields):
    config = SearchConfig(
        method="POST",
        query_field="q",
        key_name="token",
        results_path="items",
        title_path="title",
        link_path="url",
        text_path="text",
        **fields,
    )
    return GenericSearch(
        "https://example.org", config, "a+b", network, internal=internal, label="NewSearch"
    )


def test_partial_results_keep_the_link_even_when_fields_only_appear_after_the_limit():
    items = [
        {"url": "https://a", "title": None, "text": "First"},
        {"url": "https://b"},
        {"url": "https://c", "title": "C"},
    ]
    network = FakeNetwork(
        {"example.org": ["1.1.1.1"]}, {"https://example.org": reply(json.dumps({"items": items}))}
    )
    results = custom(network).search("test", limit=2)
    assert [(r.title, r.snippet) for r in results] == [("https://a", "First"), ("https://b", "")]


def test_internal_json_post_body_key_fixed_header_and_client_side_limits():
    item = {"title": "A", "url": "https://a", "text": "x" * 700}
    data = {"items": [dict(item, url="javascript:bad"), item, item]}
    network = FakeNetwork(
        {"example.org": ["10.1.2.3"]}, {"https://example.org": reply(json.dumps(data))}
    )
    result = custom(
        network,
        internal=True,
        key_place="body",
        fixed=[{"place": "header", "name": "X-Foo", "value": "bar"}],
    ).search("test", limit=1)
    assert len(result) == 1 and result[0].snippet == "x" * 600
    sent = network.sent[0]
    assert json.loads(sent.body) == {"q": "test", "token": "a+b"}
    assert sent.headers["X-Foo"] == "bar" and "a+b" not in repr(sent)


@pytest.mark.parametrize(
    ("internal", "blocked"),
    [
        (False, "10.0.0.1"),
        (True, "127.0.0.1"),
        (True, "::1"),
        (True, "169.254.169.254"),
        (True, "::ffff:169.254.169.254"),
        (True, "224.0.0.1"),
        (True, "fe80::1"),
        (True, "fd00:ec2::254"),
        (True, "ff02::1"),
    ],
)
def test_one_unsafe_address_blocks_the_whole_request(internal, blocked):
    network = FakeNetwork({"example.org": ["8.8.8.8", "1.1.1.1", "9.9.9.9", blocked]})
    with pytest.raises(SearchError, match="NewSearch resolves to a blocked address"):
        custom(network, internal=internal).search("test", limit=3)
    assert not network.sent


@pytest.mark.parametrize(
    ("page", "message"),
    [
        (reply("{}", status=302), "302"),
        (reply("{}", status=400), "HTTP 400. Check the API key and the settings."),
        (reply("{}", status=401), "API key"),
        (reply("{}", status=422), "HTTP 422. Check the API key and the settings."),
        (reply("html"), "JSON"),
        (
            reply('{"data":{"results":[]}}'),
            "No list of results at `items`. The answer has a list at `data.results`.",
        ),
        (reply('{"items":[{"link":"a","a%2Bb":"a+b"}]}'), "link"),
        (reply('{"items":[{"url":"https://a"}]}'), "title"),
        (reply('{"items":[{"url":"https://a","title":"A"}]}'), "text"),
        (reply('{"items":[{"url":"ftp://a","title":"A","text":"a"}]}'), "HTTP"),
    ],
)
def test_connector_errors(page, message):
    network = FakeNetwork({"example.org": ["8.8.8.8", "1.1.1.1"]}, {"https://example.org": page})
    with pytest.raises(SearchError) as error:
        custom(network).search("test", limit=1)
    assert str(error.value).startswith("NewSearch") and message in str(error.value)
    assert "a%2Bb" not in str(error.value) and "a+b" not in str(error.value)
    assert len(network.sent) == 1


def test_connection_failure_tries_the_next_checked_address_with_the_remaining_time():
    def respond(request):
        if request.address == "8.8.8.8":
            raise NetworkError(request.url)
        return reply('{"items":[]}')

    addresses = ["8.8.8.8", "1.1.1.1", "9.9.9.9"]
    network = FakeNetwork({"example.org": addresses}, {"https://example.org": respond})
    assert custom(network).search("test", limit=1, timeout=2) == []
    assert [r.address for r in network.sent] == addresses[:2]
    assert 0 < network.sent[1].timeout <= network.sent[0].timeout <= 2


@pytest.mark.parametrize("timeout", [False, True])
def test_network_error_quoting_url_stays_private(timeout):
    def fail(request):
        raise NetworkError(request.url, timeout=timeout)

    addresses = ["8.8.8.8", "1.1.1.1", "9.9.9.9", "8.8.4.4"]
    network = FakeNetwork({"example.org": addresses}, {"https://example.org": fail})
    message = "took too long to respond" if timeout else "could not be reached"
    with pytest.raises(SearchError, match=f"NewSearch {message}") as error:
        custom(network, key_place="url").search("test", limit=1)
    assert "a%2Bb" not in str(error.value)
    assert [r.address for r in network.sent] == addresses[: 1 if timeout else 3]


@pytest.mark.parametrize(
    "name", ["Host", "content-LENGTH", "Connection", "Transfer-Encoding", "X:Bad", "Bad\n"]
)
def test_forbidden_header_names(name):
    with pytest.raises(ValueError):
        custom(FakeNetwork(), fixed=[{"place": "header", "name": name, "value": "a"}])


def test_invalid_config_fields():
    for fields in ({"prefix": "prefix\r\n"}, {"fixed": [{"name": "x", "value": "bad\0"}]}):
        with pytest.raises(ValueError):
            custom(FakeNetwork(), **fields)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org",
        "https://admin:pw@example.org",
        "https://example.org/#token",
        "https://example.org:99999",
        "https://example.org/\npath",
    ],
)
def test_unsafe_generic_addresses_never_reach_the_network(url):
    network = FakeNetwork({"example.org": ["1.1.1.1"]})
    provider = GenericSearch(
        url, PRESETS["brave"].config, "fake", network, internal=False, label="NewSearch"
    )
    with pytest.raises(SearchError, match="NewSearch: Check the service address"):
        provider.search("test", limit=1)
    assert not network.sent


@pytest.mark.parametrize(
    "fields",
    [
        {"key_name": "hOSt"},
        {"key_name": "X\nKey"},
        {"key_place": "body"},
        {"query_list": True},
        {"key_name": "q", "key_place": "url"},
        {"fixed": [{"place": "header", "name": "X", "value": "x\r\ny"}]},
    ],
)
def test_unsafe_or_incompatible_get_fields_are_refused(fields):
    with pytest.raises(ValueError):
        SearchConfig.model_validate({**PRESETS["brave"].config.model_dump(), **fields})


def test_preview_and_results_remove_echoes_before_the_character_cut():
    key = "a+ /?"
    data = {
        "items": [{"title": key, "url": "https://a", "text": "a%2B%20%2F%3F"}],
        "echo": "a%2b+%2f%3f",
        "padding": " " * 5000,
    }
    network = FakeNetwork(
        {"example.org": ["8.8.8.8"]}, {"https://example.org": reply(json.dumps(data))}
    )
    preview = []
    provider = GenericSearch(
        "https://example.org", custom(network).config, key, network, internal=False, preview=preview
    )
    result = provider.search("test", limit=1)
    assert result[0].snippet == result[0].title == "[redacted]"
    assert len(preview[0]) == 4000 and preview[0].count("[redacted]") == 3


def test_a_slow_lookup_exhausts_the_budget_without_sending_the_key():
    from threading import Event

    release = Event()
    timed_out = Event()

    class SlowDns(FakeNetwork):
        def resolve(self, host, port):
            if not release.wait(timeout=2):
                timed_out.set()
            return ["1.1.1.1"]

    network = SlowDns()
    try:
        with pytest.raises(SearchError, match="NewSearch took too long to respond"):
            custom(network).search("test", limit=1, timeout=0.01)
        assert not timed_out.is_set()
    finally:
        release.set()
    assert not network.sent
