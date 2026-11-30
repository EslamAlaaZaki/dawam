"""Files a member @mentions in a message (#659): what of them reaches the model.

A mention attaches the file to that message only. Its stored text (an image's description)
goes in full, quoted as data like a tool result, while it fits the budget: at most
``MENTION_SHARE`` of the answering model's window for all of one message's files, and
``MAX_FILE_TOKENS`` per file, filled smallest first. Any other file, and every file when the
Workspace does not share documents with the AI, goes as a reference: its name, source and
id, with how to look inside it (a spreadsheet also shows its columns and first rows).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from dawam.modules.files import MentionedFile

from .context import estimate_tokens
from .file_query import CSV_MIME, XLSX_MIME
from .injection import Inspector, warn
from .prompt import quote_data

MAX_MENTIONS = 50
"""File ids one message may mention (a technical cap, not a product limit)."""
MAX_MENTION_IDS = 500
"""Ids one request may list before duplicates are dropped; ``MAX_MENTIONS`` caps the rest."""
MENTION_SHARE = 0.25
"""The share of the answering model's window one message's mentioned files may fill."""
MAX_FILE_TOKENS = 8000
"""The most tokens of one mentioned file sent in full."""
DEFAULT_WINDOW = 32_768
"""The window assumed when the model's is unknown."""
PREVIEW_ROWS = 5
"""Rows of an over-budget spreadsheet shown with its columns."""
SPREADSHEET_MIMES = frozenset({CSV_MIME, XLSX_MIME})

HEADER = (
    "Files the member mentioned with this message. Answer from them first and cite them by name."
)
WITHHELD = (
    "Its text is withheld: the Workspace does not share documents with the AI (AI privacy: "
    "Documents is off). Say so if the answer needs it."
)


@dataclass(frozen=True)
class Preview:
    """The first rows of a spreadsheet, personal-data columns masked."""

    columns: list[str]
    rows: list[list[Any]]


def mention_budget(window: int | None) -> int:
    """The tokens of file text one message's mentions may fill: ``MENTION_SHARE`` of
    ``window``. The earlier messages of the history share one such budget between them."""
    return int((window or DEFAULT_WINDOW) * MENTION_SHARE)


def in_full(sizes: Sequence[int], window: int | None, budget: int | None = None) -> list[bool]:
    """Which of files of ``sizes`` (estimated tokens) go in full: smallest first, each at most
    ``MAX_FILE_TOKENS``, all together at most ``budget`` (default: ``mention_budget``)."""
    budget = mention_budget(window) if budget is None else budget
    chosen = [False] * len(sizes)
    used = 0
    for i in sorted(range(len(sizes)), key=lambda i: sizes[i]):
        if sizes[i] <= MAX_FILE_TOKENS and used + sizes[i] <= budget:
            chosen[i] = True
            used += sizes[i]
    return chosen


def _about(file: MentionedFile) -> str:
    return f"file: {file.file.name}\nsource: {file.source.name}\nfile_id: {file.file.id}"


def _source(file: MentionedFile) -> str:
    return f"mentioned-file:{file.file.id}"


def mention_block(
    files: Sequence[MentionedFile],
    window: int | None,
    *,
    shared: bool,
    preview: Callable[[MentionedFile], Preview | None],
    inspect: Inspector,
    budget: int | None = None,
) -> tuple[str, int]:
    """The text added to the member's message for ``files``, and the tokens of file text it
    sent in full (at most ``budget``, default ``mention_budget``). ``shared``: the Workspace
    shares documents with the AI (else only references go). ``preview`` gives an
    over-budget spreadsheet's first rows (``None``: it cannot be read). A file's text that
    looks like a prompt injection still goes, under a warning."""
    sizes = [estimate_tokens(f.text) for f in files]
    full = in_full(sizes, window, budget) if shared else [False] * len(files)
    used = sum(size for size, whole in zip(sizes, full, strict=True) if whole)
    parts = [HEADER]
    for file, size, whole in sorted(zip(files, sizes, full, strict=True), key=lambda part: part[1]):
        if whole:
            quoted = quote_data(_source(file), f"{_about(file)}\n\n{file.text}")
            parts.append(warn(quoted) if inspect(file.text) else quoted)
            continue
        if not shared:
            parts.append(f"{quote_data(_source(file), _about(file))}\n{WITHHELD}")
            continue
        about = f"{_about(file)}\nsize: about {size} tokens"
        rows = preview(file) if file.file.mime in SPREADSHEET_MIMES else None
        if rows is not None:
            table = json.dumps(
                {"columns": rows.columns, f"first_{PREVIEW_ROWS}_rows": rows.rows},
                ensure_ascii=False,
                default=str,
            )
            parts.append(
                quote_data(_source(file), f"{about}\n{table}")
                + "\nToo large to include in full. Answer questions about its data with "
                f'query_file (file_id "{file.file.id}").'
            )
        else:
            parts.append(
                quote_data(_source(file), about)
                + "\nToo large to include in full. Search inside it with search_documents "
                f'(file_ids: ["{file.file.id}"]), or read a text file with read_file.'
            )
    return "\n\n".join(parts), used


@dataclass(frozen=True)
class PastMention:
    """A file mentioned with an earlier message."""

    file_id: uuid.UUID
    name: str
    source: str
    deleted: bool


def history_note(mentions: Sequence[PastMention]) -> str:
    """What an earlier message carries in the history about mentioned files it can no longer
    attach: their names and ids, and which no longer exist."""
    if not mentions:
        return ""
    lines = [
        f"- {m.name} ({m.source}), file_id {m.file_id}"
        + (": deleted since, it no longer exists" if m.deleted else ": it has no text right now")
        for m in mentions
    ]
    note = "\n\nFiles mentioned with this message that cannot be attached:\n" + quote_data(
        "mentioned-files", "\n".join(lines)
    )
    gone = [str(m.file_id) for m in mentions if m.deleted]
    if gone:
        note += f"\nDeleted since, so they no longer exist: file_id {', '.join(gone)}."
    return note
