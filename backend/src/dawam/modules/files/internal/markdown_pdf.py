"""A Markdown file as a PDF (spec §6.17): markdown-it-py to HTML, WeasyPrint to PDF.

Fonts, the DAWAM mark and the licence ship in ``markdown_pdf_assets``. WeasyPrint is imported
only when a PDF is asked for, so the app still starts where Pango is missing; the download
then answers 503 ``pdf_unavailable``. While rendering, the ``url_fetcher`` serves only the
bundled assets: an image with a remote or ``file:`` URL in the Markdown is left out, never
fetched.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token

from dawam.platform.errors import ApiError

_log = logging.getLogger(__name__)
_ASSETS = Path(__file__).parent / "markdown_pdf_assets"
_ASSETS_URI = _ASSETS.as_uri()

# DESIGN.md tokens (Precision minimal), light.
_CSS = """
@font-face { font-family: Geist; src: url(@@ASSETS@@/Geist-Regular.ttf); font-weight: 400; }
@font-face { font-family: Geist; src: url(@@ASSETS@@/Geist-Italic.ttf); font-weight: 400;
             font-style: italic; }
@font-face { font-family: Geist; src: url(@@ASSETS@@/Geist-Medium.ttf); font-weight: 500; }
@font-face { font-family: Geist; src: url(@@ASSETS@@/Geist-SemiBold.ttf); font-weight: 600; }
@font-face { font-family: GeistMono; src: url(@@ASSETS@@/GeistMono-Regular.ttf); font-weight: 400; }
@font-face { font-family: GeistMono; src: url(@@ASSETS@@/GeistMono-Medium.ttf); font-weight: 500; }

@page {
  size: A4;
  margin: 22mm 18mm;
  @top-left {
    content: url(@@ASSETS@@/dawam-mark.svg) "  DAWAM";
    font: 600 9pt Geist, sans-serif; color: #16161A; vertical-align: bottom;
    padding-bottom: 5pt; width: 50%; border-bottom: 1px solid #E6E6E9;
  }
  @top-right {
    content: "@@WORKSPACE@@";
    font: 500 8pt Geist, sans-serif; color: #5F5F6B; vertical-align: bottom;
    padding-bottom: 5pt; width: 50%; border-bottom: 1px solid #E6E6E9;
  }
  @bottom-left {
    content: "@@NAME@@  \\00B7  @@DATE@@";
    font: 400 8pt GeistMono, monospace; color: #71717A;
  }
  @bottom-right {
    content: "Page " counter(page) " of " counter(pages);
    font: 500 8pt Geist, sans-serif; color: #71717A;
  }
}

html { font-family: Geist, "DejaVu Sans", sans-serif; font-size: 10pt; line-height: 1.45;
       color: #16161A; }
body { margin: 0; }
h1, h2, h3, h4, h5, h6 { font-weight: 600; line-height: 1.3; page-break-after: avoid; }
h1 { font-size: 18pt; margin: 0 0 12pt; padding-bottom: 8pt; border-bottom: 1px solid #E6E6E9; }
h2 { font-size: 13.5pt; margin: 18pt 0 6pt; }
h3 { font-size: 11.25pt; font-weight: 500; margin: 14pt 0 4pt; }
h4, h5, h6 { font-size: 10pt; font-weight: 500; margin: 12pt 0 4pt; color: #5F5F6B; }
p { margin: 0 0 6pt; }
ul, ol { margin: 0 0 6pt; padding-left: 16pt; }
li { margin: 2pt 0; }
a { color: #5B5BD6; text-decoration: none; }
strong { font-weight: 600; }
hr { border: 0; border-top: 1px solid #E6E6E9; margin: 14pt 0; }
img { max-width: 100%; }
blockquote { margin: 0 0 6pt; padding: 2pt 0 2pt 10pt; border-left: 2px solid #D4D4D8;
             color: #5F5F6B; }
code { font-family: GeistMono, "DejaVu Sans Mono", monospace; font-size: 8.75pt;
       background: #F4F4F5; border-radius: 4px; padding: 0.5pt 3pt; }
pre { background: #FAFAFA; border: 1px solid #E6E6E9; border-radius: 6px; padding: 8pt 10pt;
      white-space: pre-wrap; page-break-inside: avoid; margin: 0 0 8pt; }
pre code { background: none; padding: 0; font-size: 8.5pt; }
table { width: 100%; border-collapse: collapse; margin: 4pt 0 10pt; font-size: 8.75pt;
        line-height: 1.35; }
thead { display: table-header-group; }
tr { page-break-inside: avoid; }
th { background: #FAFAFA; font-weight: 500; color: #5F5F6B; text-align: left; }
th, td { border: 1px solid #E6E6E9; padding: 4pt 6pt; vertical-align: top; }
[dir=rtl] { text-align: right; }
th[dir=ltr], td[dir=ltr] { text-align: left; }
"""

_LETTER = re.compile(r"[A-Za-z\u0590-\u08FF]")
_CLOSING = {"list_item_close", "th_close", "td_close"}
_DIRECTED = {"paragraph_open", "heading_open", "list_item_open", "th_open", "td_open"}


def _direction(inline: Token | None) -> str:
    """``rtl`` when the first strong letter of the inline's text (code spans skipped) is
    Arabic or Hebrew, else ``ltr`` (also for a block with no text)."""
    if inline is None:
        return "ltr"
    text = "".join(c.content for c in (inline.children or []) if c.type != "code_inline")
    first = _LETTER.search(text)
    return "rtl" if first is not None and first.group(0) >= "\u0590" else "ltr"


def _next_inline(tokens: list[Token], start: int) -> Token | None:
    """The next inline token, not looking past the end of an empty list item or cell."""
    for token in tokens[start:]:
        if token.type == "inline":
            return token
        if token.type in _CLOSING:
            return None
    return None


def _set_directions(state: StateCore) -> None:
    """Core rule: ``dir`` on each block from its own text (WeasyPrint ignores ``dir="auto"``);
    a table whose first header cell is right to left flips its columns."""
    tokens = state.tokens
    for index, token in enumerate(tokens):
        if token.type in _DIRECTED:
            token.attrSet("dir", _direction(_next_inline(tokens, index + 1)))
        elif token.type == "table_open":
            first = next(
                (k for k in range(index, len(tokens)) if tokens[k].type == "th_open"), None
            )
            if first is not None and _direction(_next_inline(tokens, first + 1)) == "rtl":
                token.attrSet("dir", "rtl")


def markdown_html(text: str) -> str:
    """The Markdown as an HTML body. Raw HTML in it is shown as text; a single line break
    is kept (``<br>``); blocks carry ``dir`` (see ``_set_directions``)."""
    parser = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable("table")
    parser.core.ruler.push("direction", _set_directions)
    return parser.render(text)


def _css_string(value: str) -> str:
    """``value`` as the inside of a CSS string; ``<``, ``>`` and ``&`` are escaped so a name
    cannot end the ``<style>`` element."""
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("<", "\\3C ")
        .replace(">", "\\3E ")
        .replace("&", "\\26 ")
        .replace("\r", "")
        .replace("\n", "\\A ")
    )


_BUNDLED = {path.as_uri(): path for path in _ASSETS.iterdir()}
_MIME = {".ttf": "font/ttf", ".svg": "image/svg+xml"}


def _bundled_only_fetcher() -> Any:
    """WeasyPrint's URL fetcher serving the bundled assets only; any other URL (remote,
    ``file:``, ``data:``) is refused and WeasyPrint leaves that image out."""
    from weasyprint.urls import URLFetcher, URLFetcherResponse

    class BundledOnly(URLFetcher):
        def fetch(self, url: str, headers: Any = None) -> Any:
            path = _BUNDLED.get(url)
            if path is None:
                raise ValueError(f"Not fetched: {url[:80]}")
            return URLFetcherResponse(
                url, body=path.read_bytes(), headers={"Content-Type": _MIME[path.suffix]}
            )

    return BundledOnly()


def render_markdown_pdf(text: str, file_name: str, workspace_name: str, today: date) -> bytes:
    """The Markdown file as an A4 PDF: DAWAM header, file name and date footer, page numbers.
    Raises 503 ``pdf_unavailable`` where WeasyPrint (Pango) cannot load."""
    try:
        from weasyprint import HTML
    except (ImportError, OSError):
        raise ApiError(
            503, "pdf_unavailable", "PDF download is not available on this server."
        ) from None
    values = {
        "ASSETS": _ASSETS_URI,
        "WORKSPACE": _css_string(workspace_name),
        "NAME": _css_string(file_name),
        "DATE": f"{today.day} {today:%b} {today.year} UTC",
    }
    css = re.sub(r"@@(\w+)@@", lambda m: values[m.group(1)], _CSS)
    document = (
        f"<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(file_name)}</title><style>{css}</style></head>"
        f"<body>{markdown_html(text)}</body></html>"
    )
    try:
        return HTML(string=document, url_fetcher=_bundled_only_fetcher()).write_pdf()
    except Exception as error:
        _log.exception("Rendering %s as a PDF failed", file_name)
        raise ApiError(500, "pdf_failed", "The PDF could not be created from this file.") from error
