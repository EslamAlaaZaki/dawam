"""An .md file downloads as a PDF (spec §6.17): the HTML step, the renderer's isolation and the
`format=pdf` download. Rendering needs WeasyPrint with Pango, so those tests skip where it
cannot load (CI on Linux runs them)."""

from __future__ import annotations

import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from dawam.modules.files.internal.markdown_pdf import markdown_html, render_markdown_pdf
from dawam.modules.llm import Reply
from tests.assistant import test_chat
from tests.assistant.test_file_generation import model, suggestions, warehouse  # noqa: F401
from tests.assistant.test_source_tools import use
from tests.files.test_files import error_code, system, upload
from tests.roles import RoleClients
from tests.warehouse.test_ddl import modelled  # noqa: F401


def _weasyprint_loads() -> bool:
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        return False
    return True


needs_pdf_engine = pytest.mark.skipif(
    not _weasyprint_loads(), reason="WeasyPrint (Pango) cannot load here"
)


def test_a_single_line_break_is_kept():
    assert "one<br />\ntwo" in markdown_html("one\ntwo")


def test_raw_html_is_shown_as_text_never_run():
    html = markdown_html("<script>alert(1)</script>")

    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_an_arabic_block_reads_right_to_left_and_an_english_one_left_to_right():
    html = markdown_html("# عنوان\n\nمرحبا بالعالم\n\nHello\n\n- بند\n- item")  # noqa: RUF001

    assert '<h1 dir="rtl">عنوان</h1>' in html
    assert '<p dir="rtl">مرحبا بالعالم</p>' in html
    assert '<p dir="ltr">Hello</p>' in html
    assert '<li dir="rtl">بند</li>' in html
    assert '<li dir="ltr">item</li>' in html


def test_a_table_whose_first_header_cell_is_arabic_flips_its_columns():
    arabic = markdown_html("| الاسم | Type |\n|---|---|\n| عميل | text |")
    english = markdown_html("| Name | النوع |\n|---|---|\n| id | نص |")

    assert '<table dir="rtl">' in arabic
    assert '<table dir="rtl">' not in english
    assert '<td dir="ltr">id</td>' in english


def test_an_aligned_arabic_table_still_flips_and_keeps_its_alignment():
    html = markdown_html("| الاسم | Type |\n|:---|---:|\n| عميل | text |")

    assert '<table dir="rtl">' in html
    assert '<th style="text-align:left" dir="rtl">' in html
    assert '<td style="text-align:right" dir="ltr">text</td>' in html


def test_a_nested_arabic_list_item_gets_its_own_direction():
    html = markdown_html("- item\n  - بند\n- two")

    assert '<li dir="rtl">بند' in html
    assert html.count('<li dir="ltr">') == 2


@needs_pdf_engine
def test_a_name_cannot_close_the_style_element_and_inject_html():
    from weasyprint import HTML

    captured = []
    original = HTML.__init__

    def spy(self, *args, **kwargs):
        captured.append(kwargs.get("string", ""))
        original(self, *args, **kwargs)

    HTML.__init__ = spy
    try:
        render_markdown_pdf("# a", "x</style><h1>spoof</h1>.md", "W</style>", date(2026, 12, 11))
    finally:
        HTML.__init__ = original

    assert "<h1>spoof" not in captured[0]
    assert captured[0].count("</style>") == 1


def test_a_missing_pdf_engine_answers_503_pdf_unavailable(roles: RoleClients, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fail(name, *args, **kwargs):
        if name == "weasyprint":
            raise OSError("no pango")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail)
    file = md_file(roles)

    response = download(roles, file, format="pdf")

    assert response.status_code == 503
    assert error_code(response) == "pdf_unavailable"


class _Recorder(BaseHTTPRequestHandler):
    seen: list[str] = []  # noqa: RUF012

    def do_GET(self):
        _Recorder.seen.append(self.path)
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


@needs_pdf_engine
def test_a_remote_or_file_image_is_never_fetched(tmp_path):
    local = tmp_path / "secret.png"
    local.write_bytes(b"not an image")
    _Recorder.seen.clear()
    server = HTTPServer(("127.0.0.1", 0), _Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_address[1]
        text = f"![x](http://127.0.0.1:{port}/pixel.png)\n\n![y]({local.as_uri()})\n\nDone"

        pdf = render_markdown_pdf(text, "a.md", "Bank", date(2026, 12, 11))
    finally:
        server.shutdown()

    assert pdf.startswith(b"%PDF")
    assert _Recorder.seen == []


def md_file(roles: RoleClients, name: str = "Plan.md", data: bytes = b"# Plan\n\nline\nbreak"):
    return upload(roles, system(roles), name, data).json()


def download(roles: RoleClients, file: dict, role: str = "viewer", **params):
    url = f"/api/v1/workspaces/{roles.workspace_id}/files/{file['id']}/download"
    return roles.client(role).get(url, params=params)


@needs_pdf_engine
def test_any_member_downloads_a_markdown_file_as_a_pdf(roles: RoleClients):
    file = md_file(roles)

    for role in ("viewer", "editor", "owner"):
        response = download(roles, file, role, format="pdf")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/pdf"
        assert response.content.startswith(b"%PDF")
        assert "filename*=UTF-8''Plan.pdf" in response.headers["content-disposition"]
        assert response.headers["cache-control"] == "private, no-store"
        assert response.headers["x-content-type-options"] == "nosniff"


def test_without_a_format_the_original_bytes_come_back(roles: RoleClients):
    file = md_file(roles)

    response = download(roles, file)

    assert response.content == b"# Plan\n\nline\nbreak"
    assert response.headers["content-type"].startswith("text/markdown")


def test_a_pdf_of_a_non_markdown_file_is_not_convertible(roles: RoleClients):
    file = md_file(roles, "notes.txt", b"plain")

    response = download(roles, file, format="pdf")

    assert response.status_code == 422
    assert error_code(response) == "not_convertible"


@needs_pdf_engine
def test_a_suggested_markdown_file_downloads_as_a_pdf(roles, model, warehouse, fake_llm):  # noqa: F811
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


def test_a_suggested_non_markdown_file_is_not_convertible(roles, model, modelled, fake_llm):  # noqa: F811
    status, _ = use(roles, fake_llm, "generate_file", "editor", kind="ddl")
    assert status == "ok"
    [pending] = suggestions(roles)
    url = f"/api/v1/workspaces/{roles.workspace_id}/files/suggestions/{pending['id']}/download"

    response = roles.client("viewer").get(url, params={"format": "pdf"})

    assert response.status_code == 422
    assert error_code(response) == "not_convertible"
