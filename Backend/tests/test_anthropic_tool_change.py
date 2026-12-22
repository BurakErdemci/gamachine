import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from agentic.agent_runner import _AnthropicAdapter


def _tool(name):
    return {
        "name": name,
        "description": "Look up a value",
        "parameters": {"type": "object", "properties": {}},
    }


@pytest.fixture
def runner():
    return SimpleNamespace(
        model_name="claude-opus-5-6",
        read_only=False,
        _tool_definitions=Mock(return_value=[_tool("lookup")]),
    )


@pytest.fixture
def adapter():
    adapter = _AnthropicAdapter()
    adapter.messages = [
        {"role": "user", "content": "Look up a value"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "", "signature": "signature"},
            {"type": "redacted_thinking", "data": "redacted"},
            {"type": "text", "text": "I will look it up."},
            {"type": "tool_use", "id": "call_1", "name": "lookup", "input": {}},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "call_1", "content": "42"},
        ]},
    ]
    adapter.item_ids = {id(adapter.messages[0]): 17}
    return adapter


@pytest.mark.parametrize("remaining_tools", [[], [_tool("lookup"), _tool("new_lookup")]],
                         ids=["remove-tool", "add-tool"])
def test_changed_tool_list_strips_thinking(adapter, runner, remaining_tools):
    adapter.refresh_tools(runner)
    expected = deepcopy(adapter.messages)
    expected[1]["content"] = expected[1]["content"][2:]
    runner._tool_definitions.return_value = remaining_tools

    adapter.refresh_tools(runner)

    assert adapter.messages == expected
    assert [tool["name"] for tool in adapter.tools] == [
        "web_search", *(tool["name"] for tool in remaining_tools),
    ]


def test_changed_tool_schema_strips_thinking(adapter, runner):
    adapter.refresh_tools(runner)
    expected = deepcopy(adapter.messages)
    expected[1]["content"] = expected[1]["content"][2:]
    schema = runner._tool_definitions.return_value[0]["parameters"]
    schema["properties"]["query"] = {"type": "string"}

    adapter.refresh_tools(runner)

    assert adapter.messages == expected


def test_unchanged_tool_list_keeps_all_blocks(adapter, runner):
    adapter.refresh_tools(runner)
    expected = deepcopy(adapter.messages)
    runner._tool_definitions.return_value = [_tool("lookup")]

    adapter.refresh_tools(runner)

    assert adapter.messages == expected


def test_first_tool_refresh_keeps_all_blocks(adapter, runner):
    expected = deepcopy(adapter.messages)

    adapter.refresh_tools(runner)

    assert adapter.messages == expected


def test_fold_still_strips_thinking(adapter):
    expected = deepcopy(adapter.messages)
    expected[0]["content"] = "Earlier conversation summary"
    expected[1]["content"] = expected[1]["content"][2:]

    through = adapter.fold(1, "Earlier conversation summary")

    assert through == 17
    assert adapter.messages == expected
