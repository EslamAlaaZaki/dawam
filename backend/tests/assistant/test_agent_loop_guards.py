"""The loop's guards from a failed run (#667): a call that keeps failing the same way is not
run a third time, a tool call written as text after the cap is never saved as the answer,
and a run whose tools were withdrawn at the cap ends ``tool_limit``."""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from typing import Any

from dawam.modules.assistant.internal.agent import (
    LIMIT_REACHED_ANSWER,
    PLAIN_ANSWER_REQUEST,
    REPEATED_FAILURE_MESSAGE,
    Finished,
    Text,
    ToolOutcome,
    run_agent,
)
from dawam.modules.llm import Capabilities, FakeAdapter, Gateway, Message, Reply, ToolCall, ToolSpec

LOOKUP = ToolSpec(
    "lookup", "Find it.", {"type": "object", "properties": {"id": {"type": "integer"}}}
)
TEXT_CALL = "<tool_call><function=get_object><parameter=id>7</parameter></function></tool_call>"


class Tools:
    def __init__(self, outcome: ToolOutcome) -> None:
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self._outcome = outcome

    def specs(self) -> Sequence[ToolSpec]:
        return [LOOKUP]

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.ran.append((name, arguments))
        return self._outcome


def run(
    adapter: FakeAdapter, tools: Tools, capabilities: Capabilities | None = None, **options: Any
) -> list[Any]:
    clock = itertools.count(0.0, 0.5)
    extra = {"capabilities": capabilities} if capabilities else {}
    return list(
        run_agent(
            Gateway(adapter, model="m", sleep=lambda _: None, **extra),
            tools,
            system="SYSTEM",
            history=[Message("user", "Where is it?")],
            timer=lambda: next(clock),
            **options,
        )
    )


def call(n: int, **arguments: Any) -> ToolCall:
    return ToolCall(f"c{n}", "lookup", arguments)


def test_a_call_that_failed_twice_the_same_way_is_not_run_a_third_time():
    adapter = FakeAdapter().script(
        Reply(tool_calls=(call(1, id=7),)),
        Reply(tool_calls=(call(2, id=7),)),
        Reply(tool_calls=(call(3, id=7),)),
        Reply(text="I could not find it"),
    )
    tools = Tools(ToolOutcome("no such id", "error"))

    events = run(adapter, tools)

    assert len(tools.ran) == 2
    finished = events[-1]
    assert [c.status for c in finished.tool_calls] == ["error", "error", "error"]
    third = adapter.calls[3].messages[-1].content or ""
    assert "no such id" not in third and REPEATED_FAILURE_MESSAGE in third
    assert finished.status == "completed"


def test_other_arguments_or_a_success_in_between_do_not_trip_the_guard():
    adapter = FakeAdapter().script(
        Reply(tool_calls=(call(1, id=7),)),
        Reply(tool_calls=(call(2, id=8),)),
        Reply(tool_calls=(call(3, id=7),)),
        Reply(text="done"),
    )
    tools = Tools(ToolOutcome("no such id", "error"))

    run(adapter, tools)

    assert len(tools.ran) == 3


def test_the_guarded_call_counts_toward_the_cap():
    adapter = FakeAdapter().script(
        Reply(tool_calls=(call(1, id=7),)),
        Reply(tool_calls=(call(2, id=7),)),
        Reply(tool_calls=(call(3, id=7),)),
        Reply(text="out of calls"),
    )

    events = run(adapter, Tools(ToolOutcome("no such id", "error")), max_tool_calls=3)

    assert adapter.calls[3].tools == () and events[-1].status == "tool_limit"


def test_hitting_the_cap_with_a_native_tools_model_ends_tool_limit():
    adapter = FakeAdapter().script(
        Reply(tool_calls=(call(1, id=1),)),
        Reply(tool_calls=(call(2, id=2),)),
        Reply(text="Here is what I have"),
    )

    events = run(adapter, Tools(ToolOutcome("found it", "ok")), max_tool_calls=2)

    assert adapter.calls[2].tools == ()
    assert events[-1].status == "tool_limit" and events[-1].text == "Here is what I have"


def test_a_tool_call_written_as_text_after_the_cap_is_asked_again_for_a_plain_answer():
    adapter = FakeAdapter().script(
        Reply(tool_calls=(call(1, id=1),)),
        Reply(text=TEXT_CALL),
        Reply(text="It is in orders.id"),
    )

    events = run(adapter, Tools(ToolOutcome("found it", "ok")), max_tool_calls=1)

    finished = events[-1]
    assert finished.status == "tool_limit" and finished.text == "It is in orders.id"
    asked = adapter.calls[2]
    assert asked.tools == () and asked.messages[-1].content == PLAIN_ANSWER_REQUEST
    assert "<tool_call>" not in finished.text


def test_a_second_text_tool_call_saves_the_fixed_limit_message():
    adapter = FakeAdapter().script(
        Reply(tool_calls=(call(1, id=1),)),
        Reply(text=TEXT_CALL),
        Reply(text='{"name": "lookup", "arguments": {"id": 2}}'),
    )

    events = run(adapter, Tools(ToolOutcome("found it", "ok")), max_tool_calls=1)

    finished = events[-1]
    assert len(adapter.calls) == 3
    assert finished.status == "tool_limit" and finished.text == LIMIT_REACHED_ANSWER
    assert [e.text for e in events if isinstance(e, Text)][-1] == LIMIT_REACHED_ANSWER


def test_a_limited_mode_model_gets_the_same_recovery_after_the_cap():
    adapter = FakeAdapter().script(
        Reply(text='{"tool": "lookup", "arguments": {"id": 1}}'),
        Reply(text=TEXT_CALL),
        Reply(text="It is in orders.id"),
    )

    events = run(
        adapter,
        Tools(ToolOutcome("found it", "ok")),
        Capabilities(tool_calling=False),
        max_tool_calls=1,
    )

    finished = events[-1]
    assert isinstance(finished, Finished)
    assert finished.status == "tool_limit" and finished.text == "It is in orders.id"
    assert all("<tool_call>" not in e.text for e in events if isinstance(e, Text))


ADD_COLUMN = ToolSpec("add_column", "Add it.", {"type": "object", "properties": {}})
RENAME = ToolSpec("rename", "Rename it.", {"type": "object", "properties": {}})


class Writes:
    """Two write tools: ``add_column`` fails until ``rename`` has run."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def specs(self) -> Sequence[ToolSpec]:
        return [ADD_COLUMN, RENAME]

    def is_read(self, name: str, arguments: dict[str, Any]) -> bool:
        return False

    def execute(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        self.ran.append(name)
        if name == "add_column" and "rename" not in self.ran:
            return ToolOutcome("the table is missing", "error")
        return ToolOutcome("done", "ok")


def test_a_successful_write_lets_a_call_that_failed_twice_run_again():
    add = {"name": "x"}
    adapter = FakeAdapter().script(
        Reply(tool_calls=(ToolCall("c1", "add_column", add),)),
        Reply(tool_calls=(ToolCall("c2", "add_column", add),)),
        Reply(tool_calls=(ToolCall("c3", "rename", {}),)),
        Reply(tool_calls=(ToolCall("c4", "add_column", add),)),
        Reply(text="Added"),
    )
    tools = Writes()

    events = run(adapter, tools)

    assert tools.ran == ["add_column", "add_column", "rename", "add_column"]
    assert [c.status for c in events[-1].tool_calls] == ["error", "error", "ok", "ok"]


def test_an_answer_that_only_quotes_a_tool_call_after_the_cap_is_kept():
    quoted = f"The model replied with this text:\n\n```\n{TEXT_CALL}\n```\n\nso it was not run."
    adapter = FakeAdapter().script(Reply(tool_calls=(call(1, id=1),)), Reply(text=quoted))

    events = run(adapter, Tools(ToolOutcome("found it", "ok")), max_tool_calls=1)

    assert len(adapter.calls) == 2 and events[-1].text == quoted


def test_a_bracketed_tool_call_prefix_after_the_cap_is_a_written_call():
    adapter = FakeAdapter().script(
        Reply(tool_calls=(call(1, id=1),)),
        Reply(text='  [TOOL_CALLS] [{"name": "lookup", "arguments": {"id": 2}}]'),
        Reply(text="It is in orders.id"),
    )

    events = run(adapter, Tools(ToolOutcome("found it", "ok")), max_tool_calls=1)

    assert len(adapter.calls) == 3 and events[-1].text == "It is in orders.id"
