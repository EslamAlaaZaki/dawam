"""Non-secret settings for search and page reading services, including the built-in presets."""

from __future__ import annotations

import re
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

Name = Annotated[str, Field(min_length=1, max_length=200)]
FORBIDDEN = {"host", "content-length", "transfer-encoding", "connection"}


def check_header(name: str, value: str) -> None:
    if name.lower() in FORBIDDEN or not re.fullmatch(r"[a-zA-Z0-9!#$%&'*+.^_`|~-]+", name):
        raise ValueError("Invalid or reserved header name.")
    if not value.isascii() or not value.isprintable():
        raise ValueError("Use printable ASCII for header values.")


def origin(url: str, *, internal: bool) -> tuple[str, str, int]:
    """Validate before comparing origins or giving the URL to the HTTP client."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError("Invalid address or port.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname or port == 0:
        raise ValueError("The URL must start with http:// or https://.")
    if not internal and parts.scheme != "https":
        raise ValueError("External providers require HTTPS.")
    if (
        parts.username is not None
        or "#" in url
        or "\\" in url
        or any(c.isspace() or not c.isprintable() for c in url)
    ):
        raise ValueError("The URL must not hold credentials, spaces or a fragment.")
    return parts.scheme, parts.hostname, port or (443 if parts.scheme == "https" else 80)


class FixedField(BaseModel):
    place: Literal["header", "request"] = "request"
    name: Name
    value: str = Field(max_length=4000)


class RequestConfig(BaseModel):
    method: Literal["GET", "POST"]
    key_place: Literal["header", "url", "body"] = "header"
    key_name: str = Field(default="", max_length=200)
    prefix: str = Field(default="", max_length=200)
    query_field: Name
    query_list: bool = False
    fixed: list[FixedField] = Field(default_factory=list, max_length=50)
    title_path: str = Field(default="", max_length=200)
    text_path: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if self.method == "GET" and (self.key_place == "body" or self.query_list):
            raise ValueError("A body key or list requires POST.")
        names = [
            self.query_field,
            self.title_path,
            self.text_path,
            self.key_name,
            *(
                [self.count_field, self.results_path, self.link_path]
                if isinstance(self, SearchConfig)
                else []
            ),
            *(f.name for f in self.fixed),
        ]
        if any(n and (not n.isprintable() or n.strip() != n) for n in names):
            raise ValueError("Invalid field name or path.")
        if not self.prefix.isprintable():
            raise ValueError("Invalid key prefix.")
        if self.key_place == "header" and self.key_name:
            check_header(self.key_name, self.prefix)
        headers = [f.name.lower() for f in self.fixed if f.place == "header"]
        fields = [self.query_field, *(f.name for f in self.fixed if f.place == "request")]
        if isinstance(self, SearchConfig) and self.count_field:
            fields.append(self.count_field)
        if self.key_name:
            if self.key_place == "header":
                headers.append(self.key_name.lower())
            elif self.method == "GET" or self.key_place == "body":
                fields.append(self.key_name)
        if len(set(headers)) != len(headers) or len(set(fields)) != len(fields):
            raise ValueError("Duplicate header or request field.")
        for f in self.fixed:
            if not f.value.isprintable():
                raise ValueError("Invalid fixed field value.")
            if f.place == "header":
                check_header(f.name, f.value)
        return self


class SearchConfig(RequestConfig):
    count_field: str = Field(default="", max_length=200)
    results_path: Name
    link_path: Name
    title_path: Name
    text_path: Name


class ReaderConfig(RequestConfig):
    query_field: str = Field(default="", max_length=200)
    format: Literal["json", "text"] = "json"

    @model_validator(mode="after")
    def check_answer(self) -> Self:
        if self.format == "json" and not self.text_path:
            raise ValueError("Enter the path to the page text.")
        return self

    def check_url(self, url: str) -> None:
        templated = "{url}" in url
        if templated and (url.count("{url}") != 1 or "{url}" in urlsplit(url).netloc):
            raise ValueError("Use {url} once in the path or query.")
        if (
            templated
            and "{url}" in urlsplit(url).query
            and not any(
                "{url}" in field.partition("=")[2] for field in urlsplit(url).query.split("&")
            )
        ):
            raise ValueError("Put {url} in a query value.")
        if templated == bool(self.query_field) or (templated and self.query_list):
            raise ValueError("Use either a page link field or {url} in the address.")


class Preset(BaseModel):
    kind: str
    label: str
    about: str
    base_url: str
    config: SearchConfig


PRESETS = {
    p.kind: p
    for p in [
        Preset(
            kind="brave",
            label="Brave",
            about="Its own search index.",
            base_url="https://api.search.brave.com/res/v1/web/search",
            config=SearchConfig(
                method="GET",
                key_name="X-Subscription-Token",
                query_field="q",
                count_field="count",
                results_path="web.results",
                link_path="url",
                title_path="title",
                text_path="description",
            ),
        ),
        Preset(
            kind="exa",
            label="Exa",
            about="Lite search. Can return longer text.",
            base_url="https://api.exa.ai/search",
            config=SearchConfig(
                method="POST",
                key_name="x-api-key",
                query_field="query",
                count_field="numResults",
                fixed=[
                    FixedField(name="type", value="lite"),
                    FixedField(name="contents", value='{"highlights": true}'),
                ],
                results_path="results",
                link_path="url",
                title_path="title",
                text_path="highlights",
            ),
        ),
        Preset(
            kind="perplexity",
            label="Perplexity",
            about="Fast Search. Results only, no written answer.",
            base_url="https://api.perplexity.ai/search",
            config=SearchConfig(
                method="POST",
                key_name="Authorization",
                prefix="Bearer",
                query_field="query",
                count_field="max_results",
                fixed=[FixedField(name="search_type", value="fast")],
                results_path="results",
                link_path="url",
                title_path="title",
                text_path="snippet",
            ),
        ),
        Preset(
            kind="parallel",
            label="Parallel",
            about="Fast mode. Long excerpts per result.",
            base_url="https://api.parallel.ai/v1/search",
            config=SearchConfig(
                method="POST",
                key_name="x-api-key",
                query_field="search_queries",
                query_list=True,
                fixed=[FixedField(name="mode", value="fast")],
                results_path="results",
                link_path="url",
                title_path="title",
                text_path="excerpts",
            ),
        ),
        Preset(
            kind="serper",
            label="Serper",
            about="Collected by another company.",
            base_url="https://google.serper.dev/search",
            config=SearchConfig(
                method="POST",
                key_name="X-API-KEY",
                query_field="q",
                count_field="num",
                results_path="organic",
                link_path="link",
                title_path="title",
                text_path="snippet",
            ),
        ),
    ]
}


class ReaderPreset(BaseModel):
    kind: str
    label: str
    about: str
    base_url: str
    config: ReaderConfig


READER_PRESETS = {
    p.kind: p
    for p in [
        ReaderPreset(
            kind="firecrawl",
            label="Firecrawl",
            about="Uses a browser. Reads PDF, also scanned.",
            base_url="https://api.firecrawl.dev/v2/scrape",
            config=ReaderConfig(
                method="POST",
                key_name="Authorization",
                prefix="Bearer",
                query_field="url",
                text_path="data.markdown",
                title_path="data.metadata.title",
            ),
        ),
        ReaderPreset(
            kind="tavily",
            label="Tavily",
            about="Text of a page as Markdown.",
            base_url="https://api.tavily.com/extract",
            config=ReaderConfig(
                method="POST",
                key_name="Authorization",
                prefix="Bearer",
                query_field="urls",
                query_list=True,
                text_path="results.0.raw_content",
            ),
        ),
        ReaderPreset(
            kind="exa",
            label="Exa",
            about="Saved or live copy of a page. Reads PDF.",
            base_url="https://api.exa.ai/contents",
            config=ReaderConfig(
                method="POST",
                key_name="x-api-key",
                query_field="urls",
                query_list=True,
                fixed=[FixedField(name="text", value="true")],
                text_path="results.0.text",
                title_path="results.0.title",
            ),
        ),
        ReaderPreset(
            kind="parallel",
            label="Parallel",
            about="Full page as Markdown. Reads PDF.",
            base_url="https://api.parallel.ai/v1/extract",
            config=ReaderConfig(
                method="POST",
                key_name="x-api-key",
                query_field="urls",
                query_list=True,
                fixed=[FixedField(name="advanced_settings", value='{"full_content": true}')],
                text_path="results.0.full_content",
                title_path="results.0.title",
            ),
        ),
    ]
}
