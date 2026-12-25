"""Reader requests and untrusted answers through the fake network."""

import json
from urllib.parse import urlsplit

import pytest

from dawam.modules.web import READER_PRESETS, FetchError, GenericReader, ReaderConfig, SearchError
from tests.web.fakes import FakeNetwork, reply

PAGE = "https://docs.example/a?x=1&y=2"


@pytest.mark.parametrize(
    ("kind", "fields", "response"),
    [
        (
            "firecrawl",
            {"url": PAGE},
            {"data": {"markdown": "Page", "metadata": {"title": "Guide"}}},
        ),
        ("tavily", {"urls": [PAGE]}, {"results": [{"raw_content": "Page"}]}),
        ("exa", {"urls": [PAGE], "text": True}, {"results": [{"text": "Page", "title": "Guide"}]}),
        (
            "parallel",
            {"urls": [PAGE], "advanced_settings": {"full_content": True}},
            {"results": [{"full_content": "Page", "title": "Guide"}]},
        ),
    ],
)
def test_reader_preset(kind, fields, response):
    p = READER_PRESETS[kind]
    net = FakeNetwork(
        hosts={urlsplit(p.base_url).hostname: ["8.8.8.8"]},
        pages={p.base_url: reply(json.dumps(response))},
    )
    result = GenericReader(p.base_url, p.config, "sample", net, internal=False).read(PAGE)
    assert result.text == "Page" and result.title == (None if kind == "tavily" else "Guide")
    [sent] = net.sent
    assert sent.address == "8.8.8.8" and sent.method == "POST" and json.loads(sent.body) == fields
    assert sent.timeout <= 20 and sent.whole_exchange
    if kind in ("exa", "parallel"):
        assert sent.headers["x-api-key"] == "sample"
    else:
        assert sent.headers["Authorization"] == "Bearer sample"


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ("https://service.example/{url}", "https://service.example/" + PAGE),
        (
            "https://service.example/?page={url}",
            "https://service.example/?page=https%3A%2F%2Fdocs.example%2Fa%3Fx%3D1%26y%3D2",
        ),
    ],
)
def test_template_plain_text_and_key_redaction(template, expected):
    net = FakeNetwork(
        hosts={"service.example": ["8.8.8.8"]},
        pages={expected.partition("?")[0]: reply("sample token " + "a" * 510000)},
    )
    config = ReaderConfig(method="GET", key_name="X-Key", format="text")
    preview = []
    page = GenericReader(template, config, "token", net, internal=False, preview=preview).read(PAGE)
    assert net.sent[0].url == expected and net.sent[0].address == "8.8.8.8"
    assert "token" not in page.text and "token" not in preview[0]
    assert len(page.text) == 500000 and page.truncated and len(preview[0]) == 4000


@pytest.mark.parametrize(
    "url",
    [
        "https://{url}.example",
        "https://service.example{url}",
        "https://service.example/?{url}=x",
        "https://service.example/#x{url}",
    ],
)
def test_placeholder_never_changes_authority(url):
    net = FakeNetwork(hosts={"service.example": ["8.8.8.8"]})
    with pytest.raises(SearchError):
        GenericReader(url, ReaderConfig(method="GET", format="text"), "", net, internal=False).read(
            PAGE
        )
    assert net.sent == []


@pytest.mark.parametrize("body,status", [("Access denied", 200), ("", 200), ("Moved", 302)])
def test_bad_answers_are_not_pages(body, status):
    url = "https://service.example"
    net = FakeNetwork(
        hosts={"service.example": ["8.8.8.8"]},
        pages={url: reply(body, status, {"location": "https://other.example/"})},
    )
    with pytest.raises(SearchError):
        GenericReader(
            url,
            ReaderConfig(method="POST", query_field="link", format="text"),
            "",
            net,
            internal=False,
        ).read(PAGE)
    assert len(net.sent) == 1


def test_plain_reader_must_not_return_a_binary_pdf_as_text():
    url = "https://service.example"
    net = FakeNetwork(hosts={"service.example": ["8.8.8.8"]}, pages={url: reply(b"%PDF-1.7")})
    with pytest.raises(FetchError, match="PDF"):
        GenericReader(
            url,
            ReaderConfig(method="POST", query_field="link", format="text"),
            "",
            net,
            internal=False,
        ).read(PAGE)
