"""Scene visit applies the same risk and script policy to every nested step."""
import pytest

from action_risk import CRITICAL, ROUTINE, classify_unity
from providers.unity_script_tools import NESTED_UNITY_TOOLS, batch_carries_script_write

TOOL = "mcp__unityMCP__scene_visit"


@pytest.mark.parametrize("tool, params, verdict, script_write", [
    ("manage_gameobject", {"action": "create"}, ROUTINE, False),
    ("delete_script", {}, CRITICAL, True),
    ("create_script", {}, ROUTINE, True),
    ("unknown_tool", {}, CRITICAL, False),
])
def test_scene_visit_nested_risk(tool, params, verdict, script_write):
    args = {"action": "edit", "steps": [{"tool": tool, "params": params}]}
    assert classify_unity(TOOL, args).verdict == verdict
    assert batch_carries_script_write(args, field=NESTED_UNITY_TOOLS[TOOL]) == script_write


def test_scene_visit_is_a_write_even_when_reading_inside():
    args = {"action": "edit", "steps": [{"tool": "find_gameobjects", "params": {}}]}
    assert classify_unity(TOOL, args).reason == "unity_routine_write"
    assert classify_unity(TOOL, {"action": "status"}).reason == "unity_read"
