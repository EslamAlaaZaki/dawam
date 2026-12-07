"""The tool-use loop (spec §6.16).

``run_agent`` depends only on the gateway interface (``ChatGateway``: a ``Gateway`` or a
``MeteredGateway``) and a ``ToolSet``; it knows no vendor, no database and no user. It
yields ``Text`` deltas and ``ToolFinished`` reports as they happen, then one ``Finished``
that says how the run ended: ``completed``, ``tool_limit`` (the cap was hit and the model
answered with what it had), ``cancelled`` (the member pressed stop) or ``failed`` (the
provider or a budget refused; the reason is kept).

A model known to lack native tool calling runs in limited mode (``prompted.py``): the tools
are described in the system prompt and a JSON reply is parsed strictly. Before every model
call the conversation is fitted to the model's context window (``context.py``). When a
model fails before it answers and a fallback takes over (``MeteredGateway``), the step is
fitted again to the new model's window, streaming and tool calling.

With ``verify`` (jobs) the loop checks its own work before it answers: after the model
wrote something with one of the ``verify.after`` tools, it runs ``run_validation`` and
``get_score`` itself and, if validation reports errors, hands them back to the model to fix,
for at most ``verify.max_rounds`` rounds. The final summary ends with the validation result.

With ``checkpoint`` the loop reports a ``Checkpoint`` after each model step and after each
tool call; given one as ``resume`` it carries on from there, so a background job whose worker
died does not repeat the tool calls it had finished.
"""

from __future__ import annotations

import contextvars
import json
import logging
import math
import re
import time
from collections.abc import Callable, Collection, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, Literal, Protocol

from dawam.modules.llm import (
    CONTEXT_OVERFLOW,
    INVALID_TOOL_CALL,
    Capabilities,
    ChatEvent,
    Done,
    LlmError,
    Message,
    ReasoningDelta,
    TextDelta,
    ToolCall,
    ToolCallEvent,
    ToolSpec,
)
from dawam.platform.errors import ApiError
from dawam.platform.tracing import tracing

from .context import (
    FALLBACK_WINDOW,
    cap_summary,
    estimate_tokens,
    fit_messages,
    history_drop,
    prompt_budget,
    request_tokens,
    schema_tokens,
    shorten_result,
    summary_block,
)
from .injection import Inspector, flagged_parts, rule_based_inspector, warn
from .prompt import limit_note, quote_data
from .prompted import MAX_RETRIES, PromptedInvalid, correction, parse_reply, tools_prompt
from .structured import (
    KPI_CARD_TOOLS,
    KPI_CARDS_SCHEMA,
    STRUCTURE_REQUEST,
    cards_block,
    parse_cards,
)

DEFAULT_MAX_TOOL_CALLS = 100
DEFAULT_MAX_JOB_TOOL_CALLS = 150
"""The cap of a background job, which explores far more than a chat answer."""

ToolStatus = Literal["ok", "refused", "error", "skipped"]
RunStatus = Literal["completed", "tool_limit", "cancelled", "failed"]

APPROVALS = ("yes", "y", "approve", "approved", "ok", "okay", "go ahead", "proceed", "sure")
NOT_APPROVED = "The member did not approve this action, so it was not run. Do not try it again."


EMPTY_REPLY_MESSAGE = "The model returned an empty answer. Try again or pick another model."


def is_approval(answer: str) -> bool:
    """Whether the member's answer to an approval question is a yes (a fixed word list: a
    doubtful answer is a no)."""
    return answer.strip().lower().rstrip(".! ") in APPROVALS


ASK_MEMBER = "ask_member"
"""A job's tool that stops the run until the member answers; the loop itself handles it."""
LIMIT_MESSAGE = (
    "The tool-call limit for this request is used up. Answer with what you have already found."
)
PLAIN_ANSWER_REQUEST = (
    "You have no tools left: a tool call written as text is not run. Answer the member now, "
    "in plain text, with what you have already found."
)
"""Sent once when, after the cap, the model writes a tool call as text instead (#667)."""
LIMIT_REACHED_ANSWER = (
    "The tool-call limit for this request was reached before the assistant could finish. "
    "Ask again, or narrow the question."
)
"""Saved instead of the raw text when the model writes a tool call as text a second time."""
REPEAT_FAILURES = 2
"""Failures of one call (same tool, same arguments) after which it is not run again."""
REPEATED_FAILURE_MESSAGE = (
    "This exact call already failed twice, so it was not run again. Change approach: other "
    "arguments, another tool, or answer with what you have."
)
_TEXT_TOOL_CALL = re.compile(
    r"(?:<\|tool_call\|>|\[TOOL_CALLS\]|<\s*(?:tool_call|function_calls?|invoke)\b|<function="
    r"|\{\s*\"(?:name|tool)\"\s*:\s*\"[^\"]*\"\s*,\s*\"(?:arguments|parameters)\"\s*:)",
    re.IGNORECASE,
)


def _written_tool_call(text: str) -> bool:
    """Whether ``text`` is a tool call written as text: it starts with a ``<tool_call>``,
    ``<function=...>``, ``<|tool_call|>`` or ``[TOOL_CALLS]`` tag, or a JSON
    ``{"name": ..., "arguments": ...}``. An answer that only quotes one (after prose, in a
    code fence) is an answer."""
    return bool(_TEXT_TOOL_CALL.match(text.strip()))


def _failed_twice(
    call: ToolCall,
    calls: Sequence[ToolCallRecord],
    is_read: Callable[[str, dict[str, Any]], bool] | None,
) -> bool:
    """Whether this exact call (same tool, same arguments) already failed
    ``REPEAT_FAILURES`` times since the run's last successful write: a write changes the
    state, so the same call may work again (without ``is_read``, any ok call resets)."""
    failures = 0
    for c in calls:
        if c.status == "ok" and (is_read is None or not is_read(c.name, c.arguments)):
            failures = 0
        elif c.status == "error" and c.name == call.name and c.arguments == call.arguments:
            failures += 1
    return failures >= REPEAT_FAILURES


TOOL_SEARCH_THRESHOLD = 50
"""Above this many tools, only the relevant ones are sent, plus ``find_tools``. Above the
chat's full set (42), so a chat sends every tool up front: no ``find_tools`` call first."""
FIND_TOOLS_LIMIT = 5
ALWAYS_SENT = frozenset({"web_search", "web_fetch", "write_plan", "update_plan"})
"""Sent up front whenever they are offered, even with tool search on: a model asked about
the outside world never thinks to look for the web tools, and a job is told to start with
``write_plan`` (only a job is offered the plan tools) (#525)."""

FIND_TOOLS = ToolSpec(
    "find_tools",
    "Search the tools you were not given up front by what you want to do (for example "
    "'validate the warehouse'), or by their exact names. The best matches become available "
    "to call right away.",
    {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "What you want to do, or one or more exact tool names.",
            }
        },
        "required": ["query"],
    },
)


def _finder(hidden: Sequence[str]) -> ToolSpec:
    """``find_tools`` naming the ``hidden`` tools (names only): built once per run from the
    tools not sent at its start, so this text stays identical from call to call (and after a
    resume) while ``find_tools`` loads tools."""
    if not hidden:
        return FIND_TOOLS
    names = ", ".join(sorted(hidden))
    return replace(
        FIND_TOOLS, description=f"{FIND_TOOLS.description} Tools not sent up front: {names}."
    )


_VOWELS = frozenset("aeiouy")


def _stem(word: str) -> str:
    """A light, lexical stem so simple word forms meet, applied the same way to the query and
    the tools: searching, searches and searched become ``search``; mapping, mappings and
    mapped become ``map``; process and processes, file and files each meet."""
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("es") and word[:-2].endswith(("s", "x", "z", "ch", "sh")) and len(word) > 4:
        word = word[:-2]
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        stem = word[: -len(suffix)]
        if word.endswith(suffix) and len(stem) >= 3 and _VOWELS & set(stem):
            word = stem
            break
    if len(word) > 3 and word[-1] == word[-2] and word[-1] not in _VOWELS:
        word = word[:-1]  # mapp(ing) -> map; class -> clas, like clas(ses)
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def _words(text: str) -> set[str]:
    return {_stem(w) for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) > 2}


NAME_WEIGHT = 3
"""A query word found in a tool's name counts this many times a hit in its description."""

TOOL_KEYWORDS: dict[str, str] = {
    "start_kpi_auto_link": "link them",
    "get_score": "healthy health grade design quality",
    "get_relationships": "tables related relate each other",
    "draft_core_mappings": "map source",
    "explore_graph": "lineage upstream downstream trace path",
    "evaluate_dw": "design review",
    "run_validation": "validate check",
    "search_documents": "documents policy",
    "list_change_sets": "pending proposals review change set",
    "get_activity": "activity history who changed edited recently",
    "compare_objects": "compare diff difference between two tables columns versus",
}
"""Words a tool answers to besides its name (what it replaced, how members call it); scored
like name words."""


def _score(query: str, specs: Sequence[ToolSpec]) -> list[tuple[float, ToolSpec]]:
    """Each of ``specs`` scored against ``query`` by an IDF-weighted word overlap (the
    BM25 idf, damped by a square root, over ``specs``): a word in most tools ("the", "data",
    "tool") weighs little, a word in one or two weighs a lot. Plain BM25 (term-frequency
    saturation and length normalisation) scored worse on the retrieval set (#528): a tool
    description is a few words, not a document."""
    wanted = _words(query)
    names = [_words(f"{spec.name} {TOOL_KEYWORDS.get(spec.name, '')}") for spec in specs]
    descriptions = [_words(spec.description) for spec in specs]
    weight = {}
    for word in wanted:
        have = sum(1 for n, d in zip(names, descriptions, strict=True) if word in n or word in d)
        weight[word] = math.sqrt(math.log(1 + (len(specs) - have + 0.5) / (have + 0.5)))
    return [
        (
            sum(
                weight[w] * (NAME_WEIGHT * (w in name) + (w in description)) for w in sorted(wanted)
            ),
            spec,
        )
        for spec, name, description in zip(specs, names, descriptions, strict=True)
    ]


def _named(query: str, candidates: Sequence[ToolSpec]) -> list[ToolSpec]:
    """The ``candidates`` that ``query`` names exactly, in the order named."""
    by_name = {spec.name: spec for spec in candidates}
    tokens = dict.fromkeys(re.findall(r"[a-z0-9_]+", query.lower()))
    return [by_name[token] for token in tokens if token in by_name]


def search_tools(query: str, candidates: Sequence[ToolSpec]) -> list[ToolSpec]:
    """The ``candidates`` that best match ``query``, best first: the ones it names exactly
    (in the order named), then the IDF-scored ones (ties by name, no zero scores)."""
    named = _named(query, candidates)
    skip = {spec.name for spec in named}
    rest = [spec for spec in candidates if spec.name not in skip]
    scored = [(score, spec) for score, spec in _score(query, rest) if score > 0]
    scored.sort(key=lambda pair: (-pair[0], pair[1].name))
    return [*named, *(spec for _, spec in scored)][:FIND_TOOLS_LIMIT]


Summarizer = Callable[[str | None, Sequence[Message]], str | None]
"""(earlier summary, turns to fold in) -> the new summary; ``None``: could not summarise."""

DIGEST_CHARS = 300


def _digest(outcome: ToolOutcome) -> str:
    """What a later turn may learn of a result: the part kept on the run when there is one
    (never row values), else the start of the text."""
    if outcome.saved is not None:
        text = json.dumps(outcome.saved, default=str)
    else:
        text = " ".join(outcome.content.split())
    return text[:DIGEST_CHARS]


VERIFY_TOOLS = ("run_validation", "get_score")
PROPOSALS_CHECK = "validate_proposals"
DEFAULT_VERIFY_ROUNDS = 2
VERIFY_PREFIX = "verify_"
"""The id prefix of the checks the loop runs itself: they do not count against the cap."""


@dataclass(frozen=True)
class Verify:
    """Self-verification: ``after`` are the tools whose output is checked, ``max_rounds`` the
    number of fix-and-retry rounds. ``check`` validates what the run has proposed so far as a
    whole: the error messages (none: all valid), or ``None`` when nothing was proposed."""

    after: frozenset[str]
    max_rounds: int = DEFAULT_VERIFY_ROUNDS
    check: Callable[[], list[str] | None] = lambda: None


VERIFY_REQUEST = (
    "The changes you proposed do not validate. Fix what your work caused with your "
    "tools, then give your final answer. If an error is not yours to fix, say so."
)


def _parsed(outcome: ToolOutcome | None) -> dict[str, Any] | None:
    if outcome is None or outcome.status != "ok":
        return None
    try:
        data = json.loads(outcome.content)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _verification_line(
    proposed: list[str] | None, validation: dict[str, Any] | None, score: dict[str, Any] | None
) -> str:
    """The sentence the final summary ends with; what could not be checked says so."""
    parts = []
    if proposed is not None:
        parts.append(f"Proposed changes: {len(proposed)} errors.")
    if validation is None:
        warehouse = "validation could not be run"
    else:
        warehouse = (
            f"validation {validation.get('error_count', 0)} errors / "
            f"{validation.get('warning_count', 0)} warnings"
        )
    if score is not None:
        warehouse += f"; score {score.get('score')} (grade {score.get('grade')})"
    parts.append(f"Current warehouse: {warehouse}.")
    return "Verification: " + " ".join(parts)


def _counted(calls: Sequence[ToolCallRecord]) -> int:
    """The calls that count against the tool-call cap (not the loop's own checks)."""
    return sum(1 for c in calls if not c.id.startswith(VERIFY_PREFIX))


class ChatGateway(Protocol):
    def capabilities(self) -> Capabilities: ...

    def chat(
        self,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec] = (),
        stream: bool = False,
        *,
        json_schema: dict[str, Any] | None = None,
    ) -> Iterator[ChatEvent]: ...


@dataclass(frozen=True)
class ToolOutcome:
    content: str
    status: ToolStatus
    saved: dict[str, Any] | None = None
    """What of the result may be kept on the run (never row values); ``None``: nothing."""


class ToolSet(Protocol):
    def specs(self) -> Sequence[ToolSpec]:
        """The tools to offer the model."""
        ...

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        """Run one tool call. Never raises for an ordinary failure: it says ``refused`` or
        ``error`` in the outcome."""
        ...

    # Optionally ``is_read(name, arguments) -> bool``: True for a call that saves nothing and
    # may run beside other reads of the same turn. A set without it runs every call in order.
    # Optionally ``approval(name, arguments) -> str | None``: the question to put to the member
    # before the call may run (the run pauses like ``ask_member``); such a call never runs in a
    # batch. Only a member's yes (``is_approval``) lets it run.


@dataclass(frozen=True)
class ToolCallRecord:
    id: str
    name: str
    arguments: dict[str, Any]
    status: ToolStatus
    duration_ms: int
    result: dict[str, Any] | None = None
    """``ToolOutcome.saved``."""
    digest: str | None = None
    """A short digest of the result, so a later turn knows what the call found."""
    flagged: tuple[str, ...] = ()
    """What of the result looked like a prompt injection (document names or the tool)."""
    content: str | None = None
    """The result as the model received it (cut to the window), kept on the run so a follow-up
    can send it again; ``None`` for a call that produced no model-visible result."""


_DATA_TAG = re.compile(r"</?data(?:\s[^>]*)?>")
CALL_REASON_CHARS = 500


def call_line(call: ToolCallRecord) -> str:
    """A job log's line for a tool call: its name and status and, when it did not succeed,
    what it answered the model (on one line, cut short), so the log says why."""
    line = f"{call.name} {call.status}"
    if call.status == "ok" or not call.content:
        return line
    why = " ".join(_DATA_TAG.sub(" ", call.content).split())
    if len(why) > CALL_REASON_CHARS:
        why = why[: CALL_REASON_CHARS - 1] + "…"
    return f"{line}: {why}"


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Reasoning:
    """A piece of the model's reasoning, for a model set to show it: streamed to the member,
    never saved with the answer."""

    text: str


TOO_SMALL_MESSAGE = (
    "The model's context window is too small for the assistant: its instructions and tools "
    "alone do not fit. Choose a model with a larger window."
)


@dataclass(frozen=True)
class ToolFinished:
    call: ToolCallRecord


@dataclass(frozen=True)
class Finished:
    status: RunStatus
    text: str
    tool_calls: list[ToolCallRecord]
    prompt_tokens: int
    completion_tokens: int
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class Asked:
    """The run called ``ask_member`` and stopped (after a final ``Checkpoint``): give it the
    member's answer as ``run_agent(resume=..., member_answer=...)`` to go on."""

    question: str


@dataclass(frozen=True)
class Compacted:
    """The oldest ``turns`` history messages were replaced by ``summary``."""

    summary: str
    turns: int


AgentEvent = Text | Reasoning | ToolFinished | Asked | Compacted | Finished


CHECKPOINT_VERSION = 1
"""Bumped when ``Checkpoint``'s JSON changes; an older checkpoint is not resumed."""


@dataclass(frozen=True)
class Checkpoint:
    """Where a run stands after a step: the messages so far, the calls made, the calls the
    model asked for that have not run yet, and the tokens used. JSON-safe through
    ``to_json`` / ``from_json`` (jobs send no images, so none are kept)."""

    messages: tuple[Message, ...]
    calls: tuple[ToolCallRecord, ...]
    pending: tuple[ToolCall, ...]
    text: str
    prompt_tokens: int
    completion_tokens: int
    protect_from: int
    limit_hit: bool = False
    loaded: tuple[str, ...] | None = None
    """With tool search: the tools sent so far (``find_tools`` adds to them)."""
    verify_rounds: int = 0
    """Self-verification: the fix rounds used so far."""
    verified_at: int = 0
    """Self-verification: how many calls the run had when it last checked its work."""

    def to_json(self) -> dict[str, Any]:
        return {
            "version": CHECKPOINT_VERSION,
            "messages": [_message_json(m) for m in self.messages],
            "calls": [_record_json(c) for c in self.calls],
            "pending": [_call_json(c) for c in self.pending],
            "text": self.text,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "protect_from": self.protect_from,
            "limit_hit": self.limit_hit,
            "loaded": None if self.loaded is None else list(self.loaded),
            "verify_rounds": self.verify_rounds,
            "verified_at": self.verified_at,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Checkpoint | None:
        """``None`` for a checkpoint of another version: the run starts afresh."""
        if data.get("version") != CHECKPOINT_VERSION:
            return None
        return cls(
            messages=tuple(
                Message(
                    m["role"],
                    m["content"],
                    tuple(ToolCall(**c) for c in m["tool_calls"]),
                    m["tool_call_id"],
                    thinking=tuple(m.get("thinking") or ()),
                )
                for m in data["messages"]
            ),
            calls=tuple(
                ToolCallRecord(**{**c, "flagged": tuple(c["flagged"])}) for c in data["calls"]
            ),
            pending=tuple(ToolCall(**c) for c in data["pending"]),
            text=data["text"],
            prompt_tokens=data["prompt_tokens"],
            completion_tokens=data["completion_tokens"],
            protect_from=data["protect_from"],
            limit_hit=data["limit_hit"],
            loaded=None if data.get("loaded") is None else tuple(data["loaded"]),
            verify_rounds=data.get("verify_rounds", 0),
            verified_at=data.get("verified_at", 0),
        )


def _call_json(call: ToolCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "name": call.name,
        "arguments": call.arguments,
        "thought_signature": call.thought_signature,
    }


def _message_json(message: Message) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": message.content,
        "tool_calls": [_call_json(c) for c in message.tool_calls],
        "tool_call_id": message.tool_call_id,
        "thinking": list(message.thinking),
    }


def _record_json(record: ToolCallRecord) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name,
        "arguments": record.arguments,
        "status": record.status,
        "duration_ms": record.duration_ms,
        "result": record.result,
        "digest": record.digest,
        "flagged": list(record.flagged),
        "content": record.content,
    }


@dataclass
class _Run:
    text: list[str] = field(default_factory=list)
    calls: list[ToolCallRecord] = field(default_factory=list)
    prompt: int = 0
    completion: int = 0

    def finish(
        self, status: RunStatus, code: str | None = None, message: str | None = None
    ) -> Finished:
        return Finished(
            status, "".join(self.text), self.calls, self.prompt, self.completion, code, message
        )


logger = logging.getLogger(__name__)

MAX_TOOL_CALL_REJECTIONS = 2
"""Tool calls the provider may refuse in a row before the run fails."""
INVALID_TOOL_CALL_MESSAGE = (
    "The model made an invalid tool call. Sending the prompt again usually works."
)
REJECTED_CALL_NOTE = (
    "Your last tool call was rejected: {reason}. "
    "Call the tool again with arguments that match its schema."
)

MAX_PARALLEL_READS = 8
"""Most read calls of one turn that run at the same time."""


def _find(
    arguments: dict[str, Any], all_specs: Sequence[ToolSpec], loaded: set[str]
) -> ToolOutcome:
    """Run ``find_tools``: load the best matches among the tools not yet sent."""
    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        return ToolOutcome(
            "Invalid arguments for `find_tools`: query: a string is required", "error"
        )
    found = search_tools(query, [s for s in all_specs if s.name not in loaded])
    # A tool named exactly that was sent already is not loaded again, but the model hears so.
    already = [s.name for s in _named(query, [s for s in all_specs if s.name in loaded])]
    note = f"Already available to call: {', '.join(already)}." if already else ""
    if not found:
        return ToolOutcome(note or "No other tool matches. Try different words.", "ok")
    loaded.update(s.name for s in found)
    text = "\n".join(f"- {s.name}: {s.description}" for s in found)
    lines = f"These tools are now available to call:\n{text}"
    return ToolOutcome(f"{lines}\n{note}" if note else lines, "ok")


def _run_reads(
    tools: ToolSet, calls: Sequence[ToolCall], timer: Callable[[], float]
) -> list[tuple[ToolOutcome, int]]:
    """Run ``calls`` at the same time; their outcomes and durations, in the order of ``calls``.
    The tool set opens its own database session per call (services hold the engine, never a
    session), so the calls share no session."""

    def one(call: ToolCall) -> tuple[ToolOutcome, int]:
        started = timer()
        try:
            with tracing().tool_call(call.name, call.arguments) as span:
                outcome = tools.execute(call.name, call.arguments)
                span.result(outcome.status, outcome.content)
        except Exception:  # a tool set should not raise; one that does costs only its own call
            logger.exception("assistant tool failed", extra={"tool": call.name})
            outcome = ToolOutcome(f"The `{call.name}` tool failed.", "error")
        return outcome, round((timer() - started) * 1000)

    with ThreadPoolExecutor(min(len(calls), MAX_PARALLEL_READS)) as pool:
        # Each call in a copy of the caller's context, so request-scoped log fields follow.
        futures = [pool.submit(contextvars.copy_context().run, one, call) for call in calls]
        return [future.result() for future in futures]


CALLS_LEFT_WARNING_AT = 10
"""At this many tool calls left (or fewer), each result tells the model to stop researching."""


def calls_left_footer(left: int) -> str:
    """The line that ends every tool result: the calls left, and below the warning mark a
    request to wrap up (``left`` is 0 once the cap is reached)."""
    warning = (
        "Stop researching now: write your answer, or call generate_file for a long one.\n"
        if left <= CALLS_LEFT_WARNING_AT
        else ""
    )
    return f"\n{warning}[tool calls left: {left}]"


HALF_WINDOW = 0.5
"""Past this share of the window, older tool results of the run become their digests."""


TOO_LARGE_SHARE = 0.75
"""After a request refused as too large, older tool results are shortened to their digests
until the retry is at most this share of the refused size (#533)."""
SHORTENED = "[shortened to fit the provider's request limit] "


def _started(events: Iterator[ChatEvent]) -> Iterator[ChatEvent]:
    """``events`` with the first one already read: a refused request raises here, before
    anything of the reply is used."""
    try:
        first = next(events)
    except StopIteration:
        return iter(())
    return _prepend(first, events)


def _prepend(first: ChatEvent, rest: Iterator[ChatEvent]) -> Iterator[ChatEvent]:
    yield first
    yield from rest


def _prompted_form(message: Message) -> Message:
    """``message`` as limited mode writes it, for a model without native tool calling that
    took over: a tool call becomes its JSON reply, a tool result a user turn."""
    if message.role == "tool":
        return Message("user", message.content)
    if message.role == "assistant" and message.tool_calls:
        calls = "\n".join(
            json.dumps({"tool": c.name, "arguments": c.arguments}, ensure_ascii=False)
            for c in message.tool_calls
        )
        return Message("assistant", "\n\n".join(p for p in (message.content, calls) if p))
    return message


def _log_transformations(entries: Sequence[dict[str, Any]], model: str | None) -> None:
    """What the provider changed in a request (a thinking block dropped, say), for the log."""
    for entry in entries:
        logger.warning(
            "model input transformed",
            extra={
                "model": model,
                "transformation": str(entry.get("type")),
                "reason": str(entry.get("reason")),
                "path": str(entry.get("path")),
            },
        )


def _cached_counter(counter: Callable[[str], int] | None) -> Callable[[str], int]:
    """``counter`` (the gateway's real count) remembered per text, so a long conversation
    is counted once per message, not once per model call; none: the chars/4 estimate."""
    if counter is None:
        return estimate_tokens
    return lru_cache(maxsize=2048)(counter)


def _structured_answer(
    gateway: ChatGateway,
    run: _Run,
    messages: list[Message],
    answer: str,
    window: int | None,
    count: Callable[[str], int],
) -> str | None:
    """The cards block for a KPI suggestion answer, else ``None`` (also when the extra
    model call fails: the Markdown answer stands). Its usage is added to the run."""
    if not answer or not any(c.name in KPI_CARD_TOOLS and c.status == "ok" for c in run.calls):
        return None
    asked = [*messages, Message("assistant", answer), Message("user", STRUCTURE_REQUEST)]
    sent = fit_messages(asked, window, protect_from=len(asked) - 1, count=count, reserved=0)
    reply: list[str] = []
    try:
        with closing(gateway.chat(sent, (), False, json_schema=KPI_CARDS_SCHEMA)) as events:
            for event in events:
                if isinstance(event, TextDelta):
                    reply.append(event.text)
                elif isinstance(event, Done) and event.usage is not None:
                    run.prompt += event.usage.prompt_tokens
                    run.completion += event.usage.completion_tokens
    except (LlmError, ApiError):
        return None
    parsed = parse_cards("".join(reply))
    if parsed is None:
        return None
    intro, cards = parsed
    return f"{intro}\n\n{cards_block(cards)}" if intro else cards_block(cards)


def run_agent(
    gateway: ChatGateway,
    tools: ToolSet,
    *,
    system: str,
    history: Sequence[Message],
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    is_cancelled: Callable[[], bool] = lambda: False,
    timer: Callable[[], float] = time.monotonic,
    delta_poll_seconds: float = 0.0,
    summary: str | None = None,
    summarize: Summarizer | None = None,
    inspect: Inspector = rule_based_inspector,
    core_tools: Collection[str] | None = None,
    checkpoint: Callable[[Checkpoint], None] | None = None,
    resume: Checkpoint | None = None,
    member_answer: str | None = None,
    verify: Verify | None = None,
    history_results: Sequence[tuple[Message, Message]] = (),
) -> Iterator[AgentEvent]:
    """Run the conversation ``history`` (ending with the member's message) to an answer.

    ``history_results`` are the full tool results in ``history`` (each with its digest form):
    like the run's own results, the oldest become digests first when a request is too large.

    ``summary`` stands for turns left out earlier. With ``summarize`` (compaction on), turns
    that no longer fit the window are summarised into it (and reported as ``Compacted``)
    instead of being lost; if summarising fails they are dropped as without it. Every ok tool
    result goes through ``inspect`` (the light-model check, or the built-in rules): a flagged
    one still reaches the model, with a warning, and is reported on its record.

    With more than ``TOOL_SEARCH_THRESHOLD`` tools, only ``core_tools`` (none: the first
    few) and the offered ``ALWAYS_SENT`` ones are sent, plus ``find_tools``, which names the
    rest and whose matches are added to what is sent.

    ``checkpoint`` gets the run's state after each model step and each tool call; a run
    given ``resume`` starts from that state (``system`` and ``history`` are then unused):
    the calls it had not run yet run first, the finished ones are not repeated, and the
    tools ``find_tools`` loaded stay loaded.

    A call to ``ask_member`` (a job's tool) ends the run with ``Asked`` once its checkpoint is
    saved; resumed with the member's ``member_answer``, the call returns it as its result (quoted as
    data, like any tool result). At most one question is asked per model step."""
    run = _Run()
    capabilities = gateway.capabilities()
    window = capabilities.context_window
    stream = capabilities.streaming is not False
    count = _cached_counter(getattr(gateway, "count_tokens", None))
    prompted = capabilities.tool_calling is False  # limited mode: tools are described in text
    if prompted and resume is None and any(m.role == "tool" or m.tool_calls for m in history):
        converted = {id(m): _prompted_form(m) for m in history}  # earlier turns' tool exchanges
        history = [converted[id(m)] for m in history]
        history_results = [
            (converted.get(id(full), _prompted_form(full)), _prompted_form(short))
            for full, short in history_results
        ]
    system += limit_note(max_tool_calls)
    messages = [Message("system", system + (summary_block(summary) if summary else "")), *history]
    protect_from = len(history)  # the member's latest message
    limit_hit = False
    pending: list[ToolCall] = []
    verify_rounds = 0
    verified_at = 0
    if resume is not None:
        verify_rounds, verified_at = resume.verify_rounds, resume.verified_at
        messages = list(resume.messages)
        protect_from = resume.protect_from
        limit_hit = resume.limit_hit
        pending = list(resume.pending)
        run.text, run.calls = [resume.text], list(resume.calls)
        run.prompt, run.completion = resume.prompt_tokens, resume.completion_tokens
        summarize = None  # whatever was compacted is in the saved messages already
    all_specs = list(tools.specs())  # one snapshot: the tool list stays identical per call
    specs = {spec.name: spec for spec in all_specs}
    known_tools = set(specs)
    searching = len(all_specs) > TOOL_SEARCH_THRESHOLD
    loaded = {s.name for s in all_specs if core_tools is None or s.name in core_tools}
    if searching and core_tools is None:
        loaded = {s.name for s in all_specs[: TOOL_SEARCH_THRESHOLD // 2]}
    finder = FIND_TOOLS
    if searching:
        loaded |= ALWAYS_SENT & known_tools
        # Named from the tools hidden at the start (a resume works it out the same way), not
        # from what is still hidden: the text must not change within a run.
        finder = _finder([s.name for s in all_specs if s.name not in loaded])
        specs[finder.name] = finder
        known_tools.add(finder.name)
    if resume is not None and resume.loaded is not None:
        loaded = set(resume.loaded) & set(known_tools)
    shortenable: list[tuple[Message, Message]] = [] if resume else list(history_results)
    """The run's tool results and those of earlier turns, oldest first, each with its digest
    form (what a request refused as too large shortens)."""
    run_results: list[tuple[Message, Message]] = []
    """This run's own tool results; one is a digest candidate once the model has seen it."""
    seen = 0
    """How many of ``run_results`` the model has been sent."""
    retries = 0
    rejections = 0
    """Tool calls the provider refused in a row."""
    empty_retried = False
    plain_asked = False
    """Whether a tool call written as text after the cap was answered with a plain request."""
    compaction_tried = summarize is None
    last_poll = timer()
    hand_over: Callable[[LlmError], None] | None = getattr(gateway, "fall_back_from", None)
    serving = getattr(gateway, "model_id", None)
    """The model the steps are fitted to; another call of the run (a summary, a check on the
    same gateway) may hand over too, and the next step then adopts the new model."""
    """A ``MeteredGateway``'s: a model that fails before it answers hands over to the next
    fallback, and the step is prepared again for that model."""

    def ask(sent: list[Message], sent_tools: Sequence[ToolSpec]) -> Iterator[ChatEvent]:
        if hand_over is None:
            return _started(gateway.chat(sent, sent_tools, stream))
        chat: Any = gateway.chat  # the loop hands over itself, once it has refitted the step
        return _started(chat(sent, sent_tools, stream, fall_back=False))

    def adopt() -> None:
        """A fallback took over: its context window, streaming and tool calling apply from
        now on (a model without native tool calling gets the run so far in limited mode)."""
        nonlocal capabilities, window, stream, count, prompted, serving
        serving = getattr(gateway, "model_id", None)
        capabilities = gateway.capabilities()
        window = capabilities.context_window
        stream = capabilities.streaming is not False
        count = _cached_counter(getattr(gateway, "count_tokens", None))
        if capabilities.tool_calling is False and not prompted:
            converted = {id(m): _prompted_form(m) for m in messages}
            messages[:] = [converted[id(m)] for m in messages]
            for results in (shortenable, run_results):
                results[:] = [
                    (converted.get(id(full), _prompted_form(full)), _prompted_form(short))
                    for full, short in results
                ]
        prompted = capabilities.tool_calling is False

    def save() -> None:
        if checkpoint is not None:
            checkpoint(
                Checkpoint(
                    tuple(messages),
                    tuple(run.calls),
                    tuple(pending),
                    "".join(run.text),
                    run.prompt,
                    run.completion,
                    protect_from,
                    limit_hit,
                    tuple(sorted(loaded)),
                    verify_rounds,
                    verified_at,
                )
            )

    def finish_call(
        call: ToolCall, outcome: ToolOutcome, duration: int, left: int
    ) -> Iterator[AgentEvent]:
        """Report a finished call and hand its result to the model; the caller saves."""
        flagged = (
            flagged_parts(call.name, outcome.content, inspect)
            if (outcome.status == "ok" or call.name == "web_fetch") and call.name != ASK_MEMBER
            else []
        )
        sent = shorten_result(outcome.content, window)
        entry = ToolCallRecord(
            call.id,
            call.name,
            call.arguments,
            outcome.status,
            duration,
            outcome.saved,
            _digest(outcome),
            tuple(flagged),
            sent,
        )
        run.calls.append(entry)
        yield ToolFinished(entry)
        footer = calls_left_footer(max(0, left))
        tag = f"tool:{call.name if call.name in known_tools else 'unknown'}"
        quoted = quote_data(tag, sent)
        short = quote_data(tag, SHORTENED + entry.digest)
        if flagged:
            quoted, short = warn(quoted), warn(short)
        quoted += footer
        if prompted:
            result, short_result = Message("user", quoted), Message("user", short)
        else:
            result = Message("tool", quoted, tool_call_id=call.id)
            short_result = Message("tool", short, tool_call_id=call.id)
        messages.append(result)
        shortenable.append((result, short_result))
        run_results.append((result, short_result))
        pending.remove(call)

    def reject(exc: LlmError) -> Finished | None:
        """The provider refused the model's tool call (it broke the tool's schema): the model is
        told why and the step runs again; ``Finished`` (failed) after too many in a row."""
        nonlocal rejections
        rejections += 1
        if rejections >= MAX_TOOL_CALL_REJECTIONS:
            return run.finish("failed", INVALID_TOOL_CALL, INVALID_TOOL_CALL_MESSAGE)
        messages.append(Message("user", REJECTED_CALL_NOTE.format(reason=exc.message)))
        save()
        return None

    def shorten(refused: int, size: Callable[[], int]) -> bool:
        """Swap the oldest tool results for their digests until the request's ``size`` is
        at most ``TOO_LARGE_SHARE`` of ``refused`` tokens; ``False`` when nothing was swapped."""
        swapped = False
        while shortenable and size() > refused * TOO_LARGE_SHARE:
            swapped = swap_oldest() or swapped
        return swapped

    def swap_oldest() -> bool:
        full, short = shortenable.pop(0)
        at = next((i for i, m in enumerate(messages) if m is full), None)
        if at is not None:
            messages[at] = short
        return at is not None

    try:
        while True:
            if pending:  # the calls of the last model step (left over when resuming)
                executed = sum(
                    1 for c in run.calls if c.status != "skipped" and c.id[:7] != VERIFY_PREFIX
                )
                is_read = getattr(tools, "is_read", None)
                approval = getattr(tools, "approval", None)
                while pending:
                    if is_cancelled():
                        yield run.finish("cancelled")
                        return
                    # The leading run of reads goes together; a write (or find_tools) is a
                    # barrier, so every call still sees what the calls before it did.
                    batch: list[ToolCall] = []
                    if is_read is not None:
                        for c in pending[: max(0, max_tool_calls - executed)]:
                            if (
                                c.name not in specs
                                or c.name == ASK_MEMBER  # waits for a person: never in a batch
                                or _failed_twice(
                                    c, run.calls, is_read
                                )  # the guard answers it alone
                                or (approval is not None and approval(c.name, c.arguments))
                                or not is_read(c.name, c.arguments)
                            ):
                                break
                            batch.append(c)
                    if len(batch) > 1:
                        done = _run_reads(tools, batch, timer)
                        executed += len(batch)
                        for read, (outcome, duration) in zip(batch, done, strict=True):
                            yield from finish_call(
                                read, outcome, duration, max_tool_calls - executed
                            )
                        save()  # once the whole batch has finished
                        continue
                    call = pending[0]
                    if executed >= max_tool_calls:
                        limit_hit = True
                        outcome, duration = ToolOutcome(LIMIT_MESSAGE, "skipped"), 0
                    elif _failed_twice(call, run.calls, is_read):  # not run; counts toward the cap
                        outcome, duration = ToolOutcome(REPEATED_FAILURE_MESSAGE, "error"), 0
                        executed += 1
                    elif call.name == ASK_MEMBER and call.name in known_tools:
                        question = str(call.arguments.get("question", "")).strip()
                        if member_answer is None and question:
                            save()  # pending still holds this call: the answer completes it
                            yield Asked(question)
                            return
                        outcome = ToolOutcome(
                            member_answer
                            if member_answer is not None
                            else "The question was empty.",
                            "ok" if member_answer is not None else "error",
                        )
                        member_answer, duration = None, 0
                        executed += 1
                    elif (
                        approval is not None
                        and call.name in known_tools
                        and (question := approval(call.name, call.arguments))
                        and (member_answer is None or not is_approval(member_answer))
                    ):
                        if member_answer is None:
                            save()  # pending still holds this call: the answer decides it
                            yield Asked(question)
                            return
                        outcome, duration = ToolOutcome(NOT_APPROVED, "refused"), 0
                        member_answer = None
                    else:
                        member_answer = None  # an approved call: the answer is used up
                        started = timer()
                        with tracing().tool_call(call.name, call.arguments) as span:
                            if searching and call.name == FIND_TOOLS.name:
                                outcome = _find(call.arguments, all_specs, loaded)
                            else:
                                outcome = tools.execute(call.name, call.arguments)
                            span.result(outcome.status, outcome.content)
                        duration = round((timer() - started) * 1000)
                        executed += 1
                    yield from finish_call(call, outcome, duration, max_tool_calls - executed)
                    save()
            if is_cancelled():
                yield run.finish("cancelled")
                return
            if getattr(gateway, "model_id", None) != serving:
                adopt()  # handed over outside this loop
            under_cap = _counted(run.calls) < max_tool_calls
            if searching:
                visible = [s for s in all_specs if s.name in loaded] + [finder]
            else:
                visible = all_specs
            offered = visible if under_cap else ()
            answer: list[str] = []
            finish: str | None = None
            thinking: tuple[dict[str, Any], ...] = ()
            last_poll = float("-inf")  # always look at the flag when a model call begins
            extra = tools_prompt(offered) if prompted and offered else ""
            reserved = count(extra) if extra else schema_tokens(() if prompted else offered, count)
            budget = prompt_budget(window)
            if budget is not None and count(system) + reserved > budget:
                yield run.finish("failed", "context_window_too_small", TOO_SMALL_MESSAGE)
                return
            if not compaction_tried:
                compaction_tried = True
                turns = history_drop(
                    messages, window, protect_from=protect_from, count=count, reserved=reserved
                )
                text = summarize(summary, messages[1 : 1 + turns]) if summarize and turns else None
                if text:
                    summary = cap_summary(text, window)
                    del messages[1 : 1 + turns]
                    protect_from -= turns
                    messages[0] = Message("system", system + summary_block(summary))
                    yield Compacted(summary, turns)

            def prepare(
                reserved: int = reserved, extra: str = extra, protected: int = protect_from
            ) -> list[Message]:
                sent = fit_messages(
                    messages, window, protect_from=protected, count=count, reserved=reserved
                )
                if extra:
                    head = sent[0]
                    sent[0] = replace(head, content=head.content + "\n\n" + extra)
                return sent

            def size(
                sent: list[Message] | None = None, reserved: int = reserved, extra: str = extra
            ) -> int:
                """The whole request: messages plus the reserved tool schemas (the prompted
                tools text is already in the system message)."""
                messages_size = request_tokens(prepare() if sent is None else sent, count)
                return messages_size + (0 if extra else reserved)

            # Past half the window, results of this run the model has already seen become
            # digests, oldest first; the newest, and any it has not seen yet, stay whole.
            half = (window if window is not None else FALLBACK_WINDOW) * HALF_WINDOW
            while seen > 1 and request_tokens(messages, count) + (0 if extra else reserved) > half:
                full, short = run_results.pop(0)
                seen -= 1
                at = next((i for i, m in enumerate(messages) if m is full), None)
                if at is not None:
                    messages[at] = short
            seen = len(run_results)
            sent_tools = () if prompted else offered
            sent = prepare()
            try:
                try:
                    started = ask(sent, sent_tools)
                except LlmError as exc:
                    # Too large for the provider (a per-request token limit can sit far below
                    # the window): retried once with older results as digests; failing again
                    # hands over to a fallback, or ends the run.
                    if exc.code != CONTEXT_OVERFLOW or not shorten(size(sent), size):
                        raise
                    started = ask(prepare(), sent_tools)
            except LlmError as exc:
                if exc.code == INVALID_TOOL_CALL:
                    rejected = reject(exc)
                    if rejected is not None:
                        yield rejected
                        return
                    continue  # this step again, with the note
                if hand_over is None:
                    raise
                hand_over(exc)  # raises when no model is left
                adopt()
                continue  # this step again, fitted to the model that took over
            streamed = len(run.text)
            try:
                with closing(started) as events:
                    for event in events:
                        # Reading the stop flag is a query: not on every delta.
                        if timer() - last_poll >= delta_poll_seconds:
                            last_poll = timer()
                            if is_cancelled():
                                yield run.finish("cancelled")
                                return
                        if isinstance(event, ReasoningDelta):
                            yield Reasoning(event.text)
                        elif isinstance(event, TextDelta):
                            answer.append(event.text)
                            if not prompted:
                                run.text.append(event.text)
                                yield Text(event.text)
                        elif isinstance(event, ToolCallEvent):
                            if offered and not prompted:
                                asking = any(c.name == ASK_MEMBER for c in pending)
                                if not (asking and event.call.name == ASK_MEMBER):
                                    pending.append(event.call)
                        elif isinstance(event, Done):
                            finish = event.finish_reason
                            thinking = event.thinking
                            _log_transformations(event.input_transformations, serving)
                            if event.usage is not None:
                                run.prompt += event.usage.prompt_tokens
                                run.completion += event.usage.completion_tokens
            except LlmError as exc:
                if exc.code != INVALID_TOOL_CALL:
                    raise
                pending.clear()  # the calls of the rejected turn are not run
                del run.text[streamed:]  # nor does its partial text join the answer
                rejected = reject(exc)
                if rejected is not None:
                    yield rejected
                    return
                continue  # this step again, with the note
            rejections = 0
            if not "".join(answer).strip() and not (pending and not prompted):
                # No text and no tool call (thinking alone counts as nothing): never a silent
                # answer. A safety stop fails with the provider's reason; anything else is
                # asked once more, then the run fails.
                if finish == "content_filter":
                    yield run.finish(
                        "failed",
                        "content_filter",
                        "The model's provider stopped the answer (content_filter).",
                    )
                    return
                if empty_retried:
                    yield run.finish("failed", "empty_reply", EMPTY_REPLY_MESSAGE)
                    return
                empty_retried = True
                continue
            empty_retried = False
            if not under_cap and _written_tool_call("".join(answer)):
                # Tools withdrawn at the cap, yet the model wrote a call as text: never the
                # answer. Asked once for a plain one; a second time, a fixed message instead.
                del run.text[streamed:]  # what streamed is replaced by the saved answer
                if not plain_asked:
                    plain_asked = True
                    messages.append(Message("assistant", "".join(answer)))
                    messages.append(Message("user", PLAIN_ANSWER_REQUEST))
                    save()
                    continue
                answer[:] = [LIMIT_REACHED_ANSWER]
                if not prompted:  # limited mode adds the answer below
                    run.text.append(LIMIT_REACHED_ANSWER)
                    yield Text(LIMIT_REACHED_ANSWER)
            if prompted:
                reply = "".join(answer)
                verdict = parse_reply(reply, specs) if offered else None
                if isinstance(verdict, PromptedInvalid):
                    if retries >= MAX_RETRIES:
                        yield run.finish(
                            "failed",
                            "invalid_tool_call",
                            "The model could not produce a valid tool call.",
                        )
                        return
                    retries += 1
                    messages.append(Message("assistant", reply))
                    messages.append(Message("user", correction(verdict.reason)))
                    continue
                if verdict is None:
                    if reply:
                        run.text.append(reply)
                        yield Text(reply)
                else:
                    retries = 0
                    call_id = f"call_{len(run.calls) + 1}"
                    pending.append(ToolCall(call_id, verdict.name, verdict.arguments))
            if not pending:
                capped = limit_hit or (prompted and not under_cap)
                if not capped and capabilities.json_schema is not False:
                    block = _structured_answer(
                        gateway, run, messages, "".join(answer), window, count
                    )
                    if block:  # the intro and cards replace the Markdown list that streamed
                        run.text[:] = [block]
                if verify is not None and not capped:
                    # Any write in the run is checked, so a retry round that wrote nothing new
                    # still ends with the latest result; only new writes show a check call.
                    wrote = any(c.name in verify.after and c.status == "ok" for c in run.calls)
                    fresh = any(
                        c.name in verify.after and c.status == "ok" for c in run.calls[verified_at:]
                    )
                    if wrote:
                        began = timer()
                        errors = verify.check()
                        if errors is not None and fresh:
                            record = ToolCallRecord(
                                f"{VERIFY_PREFIX}{len(run.calls) + 1}",
                                PROPOSALS_CHECK,
                                {},
                                "ok",
                                round((timer() - began) * 1000),
                                None,
                                f"{len(errors)} errors",
                            )
                            run.calls.append(record)
                            yield ToolFinished(record)
                        verified_at = len(run.calls)
                        if errors and verify_rounds < verify.max_rounds:
                            verify_rounds += 1
                            report = quote_data(
                                f"tool:{PROPOSALS_CHECK}",
                                shorten_result("\n".join(f"- {e}" for e in errors), window),
                            )
                            messages.append(
                                Message("assistant", "".join(answer) or None, thinking=thinking)
                            )
                            messages.append(Message("user", f"{report}\n\n{VERIFY_REQUEST}"))
                            run.text.clear()  # the answer before the fix is not the summary
                            save()
                            continue
                        outcomes: dict[str, ToolOutcome | None] = {}
                        for name in VERIFY_TOOLS:  # the current warehouse, once, at the end
                            if name not in known_tools:
                                outcomes[name] = None
                                continue
                            began = timer()
                            with tracing().tool_call(name, {}) as span:
                                got = tools.execute(name, {})
                                span.result(got.status, got.content)
                            outcomes[name] = got
                            record = ToolCallRecord(
                                f"{VERIFY_PREFIX}{len(run.calls) + 1}",
                                name,
                                {},
                                got.status,
                                round((timer() - began) * 1000),
                                got.saved,
                                _digest(got),
                            )
                            run.calls.append(record)
                            yield ToolFinished(record)
                        verified_at = len(run.calls)
                        line = "\n\n" + _verification_line(
                            errors,
                            _parsed(outcomes["run_validation"]),
                            _parsed(outcomes["get_score"]),
                        )
                        run.text.append(line)
                        yield Text(line)
                        save()
                # Tools withdrawn at the cap end it too, for a native model as well (#667).
                yield run.finish("tool_limit" if capped or not under_cap else "completed")
                return
            if prompted:
                messages.append(Message("assistant", "".join(answer)))
            else:
                messages.append(
                    Message("assistant", "".join(answer) or None, tuple(pending), thinking=thinking)
                )
            save()  # the model is not asked for this step again
    except LlmError as exc:
        yield run.finish("failed", exc.code, exc.message)
    except ApiError as exc:
        yield run.finish("failed", exc.code, exc.message)
