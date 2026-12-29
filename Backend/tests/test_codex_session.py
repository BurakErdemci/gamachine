"""Codex app-server oturumu ve onay protokolü regresyon testleri."""
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from providers.codex_session import (
    CodexSession,
    _APP_SERVER_STREAM_LIMIT,
    _trusted_mcp_config,
)


class TestCodexCapacityErrors(unittest.IsolatedAsyncioTestCase):
    async def test_non_string_error_messages_are_coerced_and_end_the_turn(self):
        import asyncio

        for message in [123, {"a": 1}, [1, 2]]:
            with self.subTest(message=message):
                session = CodexSession(0)
                session._out_q = asyncio.Queue()

                await session._handle_notification({"method": "error", "params": {"message": message}})

                self.assertEqual(session._out_q.get_nowait(), {"type": "error", "message": str(message)})
                self.assertIsNone(session._out_q.get_nowait())
                self.assertTrue(session._out_q.empty())

    async def test_capacity_errors_end_the_turn_with_model_switch_advice(self):
        import asyncio

        advice = (
            "Seçilen Codex modeli şu an yoğun (OpenAI tarafında kapasite dolu). "
            "Biraz sonra tekrar dene ya da başka bir modele geç (örneğin GPT-6 Sol)."
        )
        payloads = [
            {"message": "Provider unavailable", "codexErrorInfo": "serverOverloaded"},
            {"message": "Selected model is at capacity. Please try a different model."},
            {
                "message": "Selected model is at capacity. Please try a different model.",
                "codexErrorInfo": {"additionalDetails": "Busy"},
            },
        ]
        for params in payloads:
            with self.subTest(params=params):
                session = CodexSession(0)
                session._out_q = asyncio.Queue()
                session._send = AsyncMock()
                session._request = AsyncMock()

                await session._handle_notification({"method": "error", "params": params})

                self.assertEqual(session._out_q.get_nowait(), {"type": "error", "message": advice})
                self.assertIsNone(session._out_q.get_nowait())
                self.assertTrue(session._out_q.empty())
                session._send.assert_not_awaited()
                session._request.assert_not_awaited()

    async def test_string_error_info_is_safe_and_other_error_details_are_preserved(self):
        import asyncio

        for params, expected in [
            ({"message": "Other failure", "codexErrorInfo": "otherError"}, "Other failure"),
            (
                {"message": "Other failure", "codexErrorInfo": {"additionalDetails": "Details"}},
                "Other failure — Details",
            ),
            (
                {"message": "Other failure", "codexErrorInfo": "otherError", "additionalDetails": "Details"},
                "Other failure — Details",
            ),
            ({"message": "Other failure"}, "Other failure"),
        ]:
            with self.subTest(params=params):
                session = CodexSession(0)
                session._out_q = asyncio.Queue()

                await session._handle_notification({"method": "error", "params": params})

                self.assertEqual(session._out_q.get_nowait(), {"type": "error", "message": expected})
                self.assertIsNone(session._out_q.get_nowait())
                self.assertTrue(session._out_q.empty())


class TestCodexItemDetails(unittest.TestCase):
    def test_mcp_tool_summary_and_parameters_include_server_and_tool(self):
        item = {
            "type": "mcpToolCall",
            "server": "unityMCP",
            "tool": "manage_scene",
            "arguments": {"action": "get_hierarchy"},
        }

        self.assertEqual(CodexSession._item_summary(item), "unityMCP · manage_scene")
        args = CodexSession._item_args(item)
        self.assertEqual(args["server"], "unityMCP")
        self.assertEqual(args["tool"], "manage_scene")
        self.assertEqual(args["arguments"], '{"action": "get_hierarchy"}')

    def test_mcp_tool_summary_without_server_uses_tool(self):
        item = {"type": "mcpToolCall", "tool": "manage_scene"}

        self.assertEqual(CodexSession._item_summary(item), "manage_scene")
        self.assertEqual(CodexSession._item_args(item), {"tool": "manage_scene"})

    def test_command_execution_keeps_command_summary(self):
        item = {"type": "commandExecution", "command": "pwd", "cwd": "workspace"}

        self.assertEqual(CodexSession._item_summary(item), "pwd")
        self.assertEqual(CodexSession._item_args(item), {"command": "pwd", "cwd": "workspace"})


class TestProtocolLimits(unittest.TestCase):
    def test_stream_limit_handles_large_unity_tool_schemas(self):
        self.assertGreater(_APP_SERVER_STREAM_LIMIT, 64 * 1024)
        self.assertLessEqual(_APP_SERVER_STREAM_LIMIT, 8 * 1024 * 1024)


class TestTrustedMcpConfig(unittest.TestCase):
    def _manager_modules(self, running: bool):
        manager_module = MagicMock()
        manager_module.unity_mcp_manager.is_running.return_value = running
        return patch.dict(sys.modules, {"unity_ai_mcp.unity_mcp_manager": manager_module})

    def test_unityai_is_approved_at_codex_layer(self):
        with self._manager_modules(running=False), patch(
            "providers.codex_session._configured_codex_mcp_names",
            return_value={"unityai"},
        ):
            config = _trusted_mcp_config()

        self.assertEqual(
            config["mcp_servers"]["unityai"]["default_tools_approval_mode"],
            "approve",
        )
        self.assertNotIn("unityMCP", config["mcp_servers"])

    def test_running_unity_mcp_is_approved_at_codex_layer(self):
        with self._manager_modules(running=True), patch(
            "providers.codex_session._configured_codex_mcp_names",
            return_value={"unityai", "unityMCP"},
        ):
            config = _trusted_mcp_config()

        self.assertEqual(
            config["mcp_servers"]["unityMCP"]["default_tools_approval_mode"],
            "approve",
        )

    def test_unregistered_unity_mcp_does_not_break_thread_config(self):
        with self._manager_modules(running=True), patch(
            "providers.codex_session._configured_codex_mcp_names",
            return_value={"unityai"},
        ):
            config = _trusted_mcp_config()

        self.assertNotIn("unityMCP", config["mcp_servers"])

    def test_forwarded_env_goes_to_registered_servers_only(self):
        # unityMCP registered but the server is down: it still gets the name,
        # so a bridge that connects later names the chat too.
        with self._manager_modules(running=False), patch(
            "providers.codex_session._configured_codex_mcp_names",
            return_value={"unityMCP", "someone_elses"},
        ):
            config = _trusted_mcp_config(forward_env=("GAMACHINE_CONVERSATION_ID",))

        self.assertEqual(config["mcp_servers"], {
            "unityMCP": {"env_vars": ["GAMACHINE_CONVERSATION_ID"]},
        })

    def test_no_forwarded_env_adds_no_env_vars(self):
        with self._manager_modules(running=True), patch(
            "providers.codex_session._configured_codex_mcp_names",
            return_value={"unityai", "unityMCP"},
        ):
            config = _trusted_mcp_config()

        for entry in config["mcp_servers"].values():
            self.assertNotIn("env_vars", entry)


class TestCodexSessionNamesItsChat(unittest.IsolatedAsyncioTestCase):
    """Codex hands a stdio MCP child only its default env + `env` + `env_vars`
    (measured, 0.157.0), so the id must be in the app-server's env AND named in
    the thread config, or neither bridge sees it."""

    def setUp(self):
        # These fakes emit no MCP status events; skip the real 1 s grace wait.
        p = patch("providers.codex_session.MCP_STARTING_GRACE_S", 0.0)
        p.start()
        self.addCleanup(p.stop)

    async def _start(self, conversation_id, **session_kwargs):
        from providers import codex_session as cs

        spawned = {}
        requests = []

        async def fake_spawn(*argv, **kwargs):
            spawned.update(argv=argv, env=kwargs["env"])
            return MagicMock()

        async def fake_request(method, params=None, timeout=None):
            requests.append((method, params))
            if method == "thread/start":
                return {"result": {"thread": {"id": "t1"}, "approvalsReviewer": "user"}}
            return {"result": {}}

        async def no_read_loop():
            return None

        manager = MagicMock()
        manager.unity_mcp_manager.is_running.return_value = True
        session = CodexSession(conversation_id, **session_kwargs)
        with patch.object(cs.asyncio, "create_subprocess_exec", side_effect=fake_spawn), \
                patch.object(session, "_request", side_effect=fake_request), \
                patch.object(session, "_notify", AsyncMock()), \
                patch.object(session, "_read_loop", side_effect=no_read_loop), \
                patch.object(cs, "_configured_codex_mcp_names",
                             return_value={"unityai", "unityMCP"}), \
                patch.dict(sys.modules, {"unity_ai_mcp.unity_mcp_manager": manager}), \
                patch.dict(os.environ, {"GAMACHINE_CONVERSATION_ID": "999"}):
            await session.start()
        self.thread_start = dict(requests)["thread/start"]
        return spawned["env"], self.thread_start["config"]

    async def test_a_chat_session_passes_its_id_to_both_servers(self):
        env, config = await self._start(7)
        self.assertEqual(env["GAMACHINE_CONVERSATION_ID"], "7")
        for name in ("unityai", "unityMCP"):
            self.assertEqual(config["mcp_servers"][name], {
                "default_tools_approval_mode": "approve",
                "env_vars": ["GAMACHINE_CONVERSATION_ID"],
            })

    async def test_tools_receive_the_token_directory_without_the_token(self):
        token_dir = "test-token-directory"
        token = "test-local-app-token"
        with patch.dict(os.environ, {"GAMACHINE_TOKEN_DIR": token_dir, "LOCAL_APP_TOKEN": token}):
            env, config = await self._start(7)
        self.assertEqual(env["GAMACHINE_TOKEN_DIR"], token_dir)
        self.assertNotIn("LOCAL_APP_TOKEN", env)
        self.assertNotIn(token, env.values())
        for name in ("unityai", "unityMCP"):
            forwarded = config["mcp_servers"][name]["env_vars"]
            self.assertIn("GAMACHINE_TOKEN_DIR", forwarded)
            self.assertNotIn("LOCAL_APP_TOKEN", forwarded)
        self.assertNotIn(token, repr(config))

    async def test_editorless_helper_gets_its_compile_workspace_and_no_editor(self):
        with patch("agentic.subagents.editorless_workspace", return_value="lane-worktree"):
            env, config = await self._start(8)
        self.assertEqual(env["GAMACHINE_COMPILE_LANE"], "lane-worktree")
        self.assertIn("GAMACHINE_COMPILE_LANE", config["mcp_servers"]["unityai"]["env_vars"])
        self.assertEqual(config["mcp_servers"]["unityMCP"], {"enabled": False})

    async def test_throwaway_ids_name_no_chat(self):
        # The backend's own env must not leak through either (999 is set).
        for conversation_id in (0, -3):
            env, config = await self._start(conversation_id)
            self.assertNotIn("GAMACHINE_CONVERSATION_ID", env)
            for entry in config["mcp_servers"].values():
                self.assertNotIn("env_vars", entry)

    async def test_chat_thread_asks_before_every_untrusted_command(self):
        # on-request + read-only left asking to the model, so a failed sandboxed
        # write never reached the step-mode card (owner test, 1 Oct 2026).
        await self._start(7)
        self.assertEqual(self.thread_start["approvalPolicy"], "untrusted")
        self.assertEqual(self.thread_start["sandbox"], "workspace-write")
        self.assertEqual(self.thread_start["approvalsReviewer"], "user")

    async def test_side_chat_thread_keeps_read_only_sandbox(self):
        await self._start(7, read_only=True)
        self.assertEqual(self.thread_start["approvalPolicy"], "on-request")
        self.assertEqual(self.thread_start["sandbox"], "read-only")
        self.assertEqual(self.thread_start["approvalsReviewer"], "user")


class TestUnityMcpReadyWait(unittest.IsolatedAsyncioTestCase):
    """start() must not return while a Unity MCP server Codex is starting is still "starting"."""

    def setUp(self):
        import providers.codex_session as cs

        self._cs = cs
        patches = [
            patch.object(cs, "MCP_STARTING_GRACE_S", 0.05),
            patch.object(cs, "MCP_READY_TIMEOUT_S", 0.3),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    @staticmethod
    def _note(name, status, error=None):
        return {
            "method": "mcpServer/startupStatus/updated",
            "params": {"threadId": "t", "name": name, "status": status, "error": error, "failureReason": None},
        }

    async def test_waits_until_ready(self):
        import asyncio

        session = CodexSession(0)
        await session._dispatch(self._note("unityMCP", "starting"))
        task = asyncio.create_task(session._wait_for_unity_mcp())
        await asyncio.sleep(0.1)
        self.assertFalse(task.done())
        await session._dispatch(self._note("unityMCP", "ready"))
        await asyncio.wait_for(task, 0.2)

    async def test_failed_returns_without_waiting_for_timeout(self):
        import asyncio

        session = CodexSession(0)
        await session._dispatch(self._note("unityMCP", "starting"))
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        task = asyncio.create_task(session._wait_for_unity_mcp())
        await asyncio.sleep(0.05)
        with self.assertLogs("providers.codex_session", level="WARNING") as logs:
            await session._dispatch(self._note("unityMCP", "failed", "boom"))
            await asyncio.wait_for(task, 0.2)
        self.assertLess(loop.time() - t0, 0.25)
        self.assertTrue(any("boom" in line for line in logs.output))

    async def test_no_unity_notification_returns_within_grace(self):
        import asyncio

        session = CodexSession(0)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await asyncio.wait_for(session._wait_for_unity_mcp(), 0.2)
        self.assertLess(loop.time() - t0, 0.2)

    async def test_starting_without_terminal_status_times_out_with_warning(self):
        import asyncio

        session = CodexSession(0)
        await session._dispatch(self._note("unityai", "starting"))
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        with self.assertLogs("providers.codex_session", level="WARNING") as logs:
            await asyncio.wait_for(session._wait_for_unity_mcp(), 1.0)
        self.assertGreaterEqual(loop.time() - t0, 0.3)
        self.assertTrue(any("unityai" in line for line in logs.output))

    async def test_non_unity_servers_are_ignored(self):
        import asyncio

        session = CodexSession(0)
        await session._dispatch(self._note("nwiro", "starting"))
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await asyncio.wait_for(session._wait_for_unity_mcp(), 0.2)
        self.assertLess(loop.time() - t0, 0.2)


class TestCodexApprovalResponses(unittest.IsolatedAsyncioTestCase):
    async def test_client_request_omits_jsonrpc_wire_field(self):
        session = CodexSession(0)
        sent = []

        async def fake_send(message):
            sent.append(message)
            session._pending[message["id"]].set_result({
                "id": message["id"],
                "result": {"ok": True},
            })

        session._send = fake_send

        response = await session._request("config/read", {})

        self.assertEqual(response["result"], {"ok": True})
        self.assertNotIn("jsonrpc", sent[0])
        self.assertEqual(sent[0]["method"], "config/read")

    async def test_client_notification_omits_jsonrpc_wire_field(self):
        session = CodexSession(0)
        session._send = AsyncMock()

        await session._notify("initialized")

        session._send.assert_awaited_once_with({"method": "initialized"})

    async def test_permissions_approval_uses_current_appserver_schema(self):
        session = CodexSession(1)
        requested = {
            "fileSystem": {"read": ["/project"]},
            "network": {"enabled": False},
        }
        session._resolve_approval = AsyncMock(return_value="accept")
        session._send = AsyncMock()

        await session._handle_server_request({
            "id": 7,
            "method": "item/permissions/requestApproval",
            "params": {"permissions": requested, "reason": "MCP tool call"},
        })

        session._send.assert_awaited_once_with({
            "id": 7,
            "result": {
                "permissions": requested,
                "scope": "turn",
            },
        })

    async def test_permissions_rejection_grants_nothing(self):
        session = CodexSession(2)
        session._resolve_approval = AsyncMock(return_value="decline")
        session._send = AsyncMock()

        await session._handle_server_request({
            "id": 8,
            "method": "item/permissions/requestApproval",
            "params": {"permissions": {"network": {"enabled": True}}},
        })

        session._send.assert_awaited_once_with({
            "id": 8,
            "result": {
                "permissions": {},
                "scope": "turn",
            },
        })

    async def test_command_approval_keeps_decision_response(self):
        session = CodexSession(3)
        session._resolve_approval = AsyncMock(return_value="accept")
        session._send = AsyncMock()

        await session._handle_server_request({
            "id": 9,
            "method": "item/commandExecution/requestApproval",
            "params": {"command": "git status"},
        })

        session._send.assert_awaited_once_with({
            "id": 9,
            "result": {"decision": "accept"},
        })

    async def test_auto_mode_approval_never_creates_a_ui_gate(self):
        from agentic import approval_mode
        approval_mode.set_mode("auto", source="test")
        session = CodexSession(4, auto_approve=True)
        session._out_q = __import__("asyncio").Queue()

        decision = await session._resolve_approval(
            "item/commandExecution/requestApproval",
            {"command": "touch Assets/test.txt"},
        )

        self.assertEqual(decision, "accept")
        self.assertTrue(session._out_q.empty())

    async def test_auto_mode_structured_question_continues_without_prompting_user(self):
        from agentic import approval_mode
        approval_mode.set_mode("auto", source="test")
        session = CodexSession(5, auto_approve=True)
        session._send = AsyncMock()

        await session._handle_server_request({
            "id": 10,
            "method": "item/tool/requestUserInput",
            "params": {"question": "Should I continue?"},
        })

        session._send.assert_awaited_once_with({
            "id": 10,
            "result": {
                "value": (
                    "Proceed using your best judgment without asking for confirmation."
                ),
            },
        })


# ── Step mode under "untrusted": reads pass, mutations card ─────────────────

import asyncio  # noqa: E402

import pytest  # noqa: E402

from providers.codex_session import _is_read_only_command  # noqa: E402

# The wire shape measured with codex-cli 0.157.0 (probe log, 1 Oct 2026).
_PS = '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command '
_CMD = "item/commandExecution/requestApproval"


@pytest.fixture
def ws(tmp_path):
    for d in ("Assets", "ProjectSettings"):
        (tmp_path / d).mkdir()
    return str(tmp_path)


@pytest.mark.parametrize("command", [
    _PS + "'Get-ChildItem'",
    _PS + "'Get-ChildItem -Name'",
    _PS + "'Get-ChildItem -File -Name'",
    _PS + "'gci -Force Assets'",
    _PS + "'Get-ChildItem -Path Assets'",
    _PS + "'Get-Content a.txt'",
    _PS + "'Get-Content Assets\\Console.cs'",
    _PS + "'cat CONTRIBUTING.md'",
    _PS + "'cat com10.txt'",
    _PS + "'Get-Content Assets\\A.cs'",
    _PS + "'Get-Content -Path Assets/A.cs'",
    _PS + "'Get-Content -LiteralPath Assets\\A.cs'",
    _PS + "'Get-Content -Raw -Encoding UTF8 Assets\\A.cs'",
    _PS + "'Get-Content -TotalCount 20 Assets\\A.cs'",
    _PS + "'Select-String -Pattern x -Path a.txt'",
    _PS + "'Select-String -Pattern Player -Path Assets\\A.cs'",
    _PS + "'rg pattern'",
    _PS + "'rg -n pattern src'",
    _PS + "'rg -n Player Assets'",
    _PS + "'rg --files'",
    _PS + "'ls'",
    _PS + "'cat a.txt'",
    _PS + "'Get-Location'",
    _PS + "'pwd'",
    "/bin/bash -lc 'ls'",
    "/bin/bash -lc 'ls -la Assets'",
    "/bin/bash -lc 'cat a.txt'",
    "/bin/bash -lc 'pwd'",
    "/bin/zsh -lc 'grep -rn Player Assets'",
    "/bin/bash -lc 'grep -rn x src'",
    "/bin/bash -lc 'ls -R Assets'",
    "/bin/bash -lc 'rg -n pattern src'",
    "/bin/bash -lc 'tree -L 2 -a Assets'",
    "/bin/bash -lc 'tree -d Assets'",
    "/bin/bash -lc 'find Assets -name A.cs -type f'",
    "/bin/bash -lc 'head -n 5 Assets/A.cs'",
    "/bin/bash -lc 'wc -l Assets/A.cs'",
    ["ls", "Assets"],
])
def test_read_only_command_is_recognised(ws, command):
    assert _is_read_only_command(command, ws, ws) is True


@pytest.mark.parametrize("command", [
    _PS + "\"Set-Content -LiteralPath 'probe.txt' -Value 'hello'\"",
    _PS + "'Remove-Item probe.txt'",
    _PS + "'Get-ChildItem > out.txt'",
    _PS + "'Get-ChildItem | Out-File x.txt'",
    _PS + "'Get-Content A.cs; Remove-Item A.cs'",
    _PS + "'Get-Content $env:TOKEN'",
    _PS + "'Get-Content Env:TOKEN'",
    _PS + "'Get-Content ..\\secret.txt'",
    _PS + "\"Get-Content '..\\secret.txt'\"",
    _PS + "'Get-Content .*\\secret.txt'",
    _PS + "'Get-ChildItem C:\\'",
    _PS + "'Get-ChildItem \\Windows'",
    _PS + "'Get-ChildItem /etc'",
    _PS + "'cat ~\\.ssh\\id_rsa'",
    _PS + "'git status'",
    _PS + "'echo hi'",
    _PS + "'Get-Location Assets'",
    _PS + "'head -n 5 A.cs'",
    "/bin/bash -lc 'cat {..,x}/secret'",
    "/bin/bash -lc 'find . -delete'",
    "/bin/bash -lc 'Get-ChildItem'",
    "cmd.exe /c dir",
    "Get-ChildItem",
    "",
    None,
])
def test_anything_else_is_not_read_only(ws, command):
    assert _is_read_only_command(command, ws, ws) is False


# command_safety reads `-Path..\x` as one flag; PowerShell binds `..\x` to
# -Path and reads outside the workspace (measured, finding #1).
@pytest.mark.parametrize("command", [
    _PS + "'Get-Content -Path..\\top.txt'",
    _PS + "'cat -Path..\\top.txt'",
    _PS + "'gc -LiteralPath..\\x'",
    _PS + "'Get-ChildItem -Path..\\'",
    _PS + "'Select-String -Pattern a -Path..\\top.txt'",
    _PS + "'Get-Content -Path..\\/./top.txt'",
    _PS + "'Get-Content -Path:..\\top.txt'",
    _PS + "'Get-Content -Path=a.txt'",
    _PS + "'Get-Content -Pa a.txt'",
    _PS + "'Get-Content -Path'",
    _PS + "'Get-Content -TotalCount x a.txt'",
    _PS + "'Get-Content -TotalCount5 a.txt'",
    _PS + "'Get-Content -Encoding x a.txt'",
    _PS + "'Get-Content -Wait a.txt'",
    _PS + "'Get-Content a..b'",
    _PS + "'Get-Content Assets\\..\\..\\top.txt'",
    _PS + "'Select-String -Pattern -x a.txt'",
    _PS + "'rg -e -x'",
    "/bin/bash -lc 'cat x/\\.\\./\\.\\./top.txt'",
    "/bin/bash -lc 'cat \\x'",
    "/bin/bash -lc 'head -n5 a.txt'",
    "/bin/bash -lc 'head -n ../x'",
    "/bin/bash -lc 'ls -lX'",
    "/bin/bash -lc 'grep -R x Assets'",
    "/bin/bash -lc 'find Assets -type l'",
    # Round 3: an attached value through a junction, and bash reading `.\.`
    # as `..` (measured: real bash read the parent's file).
    _PS + "'cat -Path.\\link\\secret.txt'",
    _PS + "'Get-Content -LiteralPath.\\link\\secret.txt'",
    _PS + "'cat -Pa.\\link\\secret.txt'",
    _PS + "'cat -PATH.\\link\\secret.txt'",
    "/bin/bash -lc 'cat .\\./top.txt'",
    "/bin/bash -lc 'ls .\\.'",
    "/bin/bash -lc 'cat Assets/.\\./.\\./top.txt'",
    "/bin/bash -lc 'grep x .\\./top.txt'",
    "/bin/bash -lc 'tail -n 3 .\\./top.txt'",
    "/bin/bash -lc 'wc -l .\\./top.txt'",
    "/bin/bash -lc 'find .\\. -name top.txt'",
    "/bin/zsh -lc 'cat .\\./top.txt'",
    "/bin/bash -c 'cat .\\./top.txt'",
])
def test_an_attached_or_unknown_option_is_not_read_only(ws, command):
    assert _is_read_only_command(command, ws, ws) is False


# Windows PowerShell 5.1 follows a workspace junction while recursing and
# lists the files behind it (measured, 1 Oct 2026: `Get-ChildItem -Recurse
# -Name` printed `link\secret.txt`). rg without -L, grep -r, ls -R and find
# did not follow it; rg -L/--follow and grep -R do.
@pytest.mark.parametrize("command", [
    _PS + "'Get-ChildItem -Recurse -Name'",
    _PS + "'Get-ChildItem -recurse'",
    _PS + "'dir -Recurse'",
    _PS + "'ls -Recurse'",
    _PS + "'Get-ChildItem Assets -Recurse -File'",
    _PS + "'gci -Recurse -Force Assets'",
    _PS + "'Get-ChildItem -Depth 2'",
    _PS + "'Get-ChildItem -Path Assets -Depth 2'",
    _PS + "'rg -L x'",
    _PS + "'rg -nL x'",
    _PS + "'rg --follow x'",
    "/bin/bash -lc 'rg -L x'",
    "/bin/bash -lc 'rg --follow x Assets'",
    "/bin/bash -lc 'grep -R x Assets'",
    "/bin/bash -lc 'grep -rR x Assets'",
])
def test_a_recursion_that_can_follow_a_junction_is_not_read_only(ws, command):
    assert _is_read_only_command(command, ws, ws) is False


# A Windows device name opens the device, not a workspace file, whatever the
# folder or extension in front of it.
@pytest.mark.parametrize("name", [
    "CON", "con", "NUL", "PRN", "AUX", "COM1", "com9", "LPT1", "lpt9",
    "nul.txt", "Assets\\NUL", "Assets/con.cs", "Assets\\aux.tar.gz",
])
@pytest.mark.parametrize("wrap", [
    lambda n: _PS + "'Get-Content " + n + "'",
    lambda n: _PS + "'Select-String -Pattern x -Path " + n + "'",
    lambda n: _PS + "'Get-ChildItem -LiteralPath " + n + "'",
    lambda n: "/bin/bash -lc 'cat " + n.replace("\\", "/") + "'",
], ids=["gc", "sls", "gci", "bash"])
def test_a_windows_device_name_is_not_read_only(ws, name, wrap):
    assert _is_read_only_command(wrap(name), ws, ws) is False


def test_an_unresolvable_path_is_not_read_only(ws):
    # realpath raised WinError 267 out of the shortcut (1 Oct 2026).
    open(os.path.join(os.path.dirname(ws), "top.txt"), "w").close()
    assert _is_read_only_command(_PS + "'cat ..\\top.txt/....'", ws, ws) is False


def test_an_os_error_in_the_check_is_not_read_only(ws, monkeypatch):
    from agentic import command_safety

    def boom(*a, **k):
        raise OSError(267, "The directory name is invalid")
    monkeypatch.setattr(command_safety, "is_auto_safe", boom)
    assert _is_read_only_command(_PS + "'Get-ChildItem'", ws, ws) is False


# The shortcut has no card behind it, so the inner script must be plain text
# that command_safety reads the way the shell does.
@pytest.mark.parametrize("command", [
    # PowerShell reads both elements of a comma array.
    _PS + "'Get-Content inside.txt,..\\secret.txt'",
    _PS + "'Get-ChildItem Assets,\\\\host\\share'",
    # PowerShell treats typographic quotes as quotes and strips them.
    _PS + "'Get-Content \N{LEFT SINGLE QUOTATION MARK}..\\secret.txt\N{RIGHT SINGLE QUOTATION MARK}'",
    _PS + "'Get-Content \N{LEFT DOUBLE QUOTATION MARK}..\\secret.txt\N{RIGHT DOUBLE QUOTATION MARK}'",
    # A glob can match a workspace junction or symlink that points outside;
    # command_safety checks the literal pattern.
    _PS + "'Get-Content */secret.txt'",
    _PS + "'Get-Content linked*/SPEC.md'",
    _PS + "'Get-Content Assets/A?.cs'",
    _PS + "'gci -Recurse -Filter *.cs Assets'",
    "/bin/bash -lc 'cat linked*/SPEC.md'",
    "/bin/bash -lc 'cat Assets/[A]/x'",
    _PS + "'Get-Content A.cs #x'",
    _PS + "'Get-Content +A.cs'",
    _PS + "'Get-Content A.cs ~'",
    _PS + "'Get-Content \"A.cs\"'",
    _PS + "'Get-Content \N{LATIN SMALL LETTER E WITH ACUTE}.cs'",
])
def test_a_script_with_anything_but_plain_characters_is_not_read_only(ws, command):
    assert _is_read_only_command(command, ws, ws) is False


@pytest.mark.parametrize("command", [
    # tree -o writes the listing to a file; -R reruns tree with -o 00Tree.html.
    "/bin/bash -lc 'tree -o .git/hooks/pre-commit'",
    "/bin/bash -lc 'tree -o=out.txt'",
    "/bin/bash -lc 'tree -ao out.txt'",
    "/bin/bash -lc 'tree -oout.txt'",
    "/bin/bash -lc 'tree --output out.txt'",
    "/bin/bash -lc 'tree \"-o\" out.txt'",
    "/bin/bash -lc 'tree -R -L 1'",
    _PS + "'tree -o out.txt'",
    # find predicates that write or run a program.
    "/bin/bash -lc 'find . -fprint out.txt'",
    "/bin/bash -lc 'find . -fprint0 out.txt'",
    "/bin/bash -lc 'find . -fprintf out.txt x'",
    "/bin/bash -lc 'find . -fls out.txt'",
    "/bin/bash -lc 'find . -ok rm'",
    "/bin/bash -lc 'find . -okdir rm'",
    "/bin/bash -lc 'find . -exec rm'",
    "/bin/bash -lc 'find . -execdir rm'",
    "/bin/bash -lc 'find . \"-delete\"'",
    # ripgrep flags that start a program, also when quoted.
    _PS + "'rg --pre sh Player'",
    _PS + "'rg -nz Player'",
    _PS + "'rg \"--pre\" sh Player'",
    "/bin/bash -lc 'rg \"--pre=sh\" Player'",
    "/bin/bash -lc 'rg -\"z\" Player'",
    "/bin/bash -lc 'rg --search-zip Player'",
    "/bin/bash -lc 'rg --hostname-bin=x Player'",
])
def test_a_read_verb_with_a_write_or_exec_option_is_not_read_only(ws, command):
    assert _is_read_only_command(command, ws, ws) is False


@pytest.fixture
def system_dirs(monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", "C:\\WINDOWS")
    monkeypatch.setenv("ProgramFiles", "C:\\Program Files")
    monkeypatch.delenv("ProgramW6432", raising=False)


@pytest.mark.parametrize("command", [
    _PS + "'Get-ChildItem'",
    '"c:\\windows\\system32\\windowspowershell\\v1.0\\POWERSHELL.EXE" -Command \'Get-ChildItem\'',
    "C:/Windows/SysWOW64/WindowsPowerShell/v1.0/powershell.exe -Command 'Get-ChildItem'",
    '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -Command \'Get-ChildItem\'',
    "/usr/bin/bash -lc 'ls'",
    "/usr/local/bin/zsh -lc 'ls'",
    "/opt/homebrew/bin/bash -lc 'ls'",
    "/bin/sh -c 'ls'",
])
def test_a_system_shell_is_unwrapped(ws, system_dirs, command):
    assert _is_read_only_command(command, ws, ws) is True


@pytest.mark.parametrize("command", [
    # A shell outside the system locations may be a workspace binary.
    ".\\tools\\sh.exe -c 'ls'",
    "tools/bash -lc 'ls'",
    "./bash -lc 'ls'",
    "C:\\Users\\x\\evil\\pwsh.exe -Command 'Get-ChildItem'",
    '"C:\\Windows\\Temp\\powershell.exe" -Command \'Get-ChildItem\'',
    '"C:\\Windows\\System32\\spool\\drivers\\color\\powershell.exe" -Command \'Get-ChildItem\'',
    '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\..\\..\\..\\Temp\\powershell.exe"'
    " -Command 'Get-ChildItem'",
    '"\\\\host\\share\\powershell.exe" -Command \'Get-ChildItem\'',
    '"C:\\Program Files\\Evil\\pwsh.exe" -Command \'Get-ChildItem\'',
    "/tmp/bash -lc 'ls'",
    "/usr/bin/../../tmp/bash -lc 'ls'",
    "/home/x/bin/zsh -lc 'ls'",
    # Right directory, wrong program.
    '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\bash.exe" -lc \'ls\'',
    "/usr/bin/python -c 'ls'",
    # Each PowerShell only in its own folder.
    '"C:\\Program Files\\PowerShell\\powershell.exe" -Command \'Get-ChildItem\'',
    '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\7\\pwsh.exe" -Command \'Get-ChildItem\'',
    '"C:\\Windows\\System32\\pwsh.exe" -Command \'Get-ChildItem\'',
])
def test_a_shell_outside_the_system_locations_is_not_unwrapped(ws, system_dirs, command):
    assert _is_read_only_command(command, ws, ws) is False


def test_the_windows_directory_comes_from_the_environment(ws, monkeypatch):
    monkeypatch.setenv("SYSTEMROOT", "D:\\Win")
    shell = "D:\\Win\\System32\\WindowsPowerShell\\v1.0\\powershell.exe -Command 'Get-ChildItem'"
    assert _is_read_only_command(shell, ws, ws) is True
    assert _is_read_only_command(_PS + "'Get-ChildItem'", ws, ws) is False


# A bare name resolves through cwd and PATH, which can hold a project binary;
# Codex always sends an absolute path (codex-cli 0.157.0 and 0.159.3).
@pytest.mark.parametrize("command", [
    "powershell -Command 'Get-ChildItem'",
    "powershell.exe -Command 'Get-ChildItem'",
    "pwsh -Command 'Get-ChildItem'",
    "pwsh.exe -Command 'Get-ChildItem'",
    "bash -lc 'ls'",
    "sh -c 'ls'",
    "zsh -lc 'ls'",
])
def test_a_bare_shell_name_is_not_unwrapped(ws, system_dirs, command):
    assert _is_read_only_command(command, ws, ws) is False


def test_a_read_from_outside_the_workspace_is_not_read_only(ws, tmp_path_factory):
    outside = str(tmp_path_factory.mktemp("outside"))
    assert _is_read_only_command(_PS + "'Get-ChildItem'", outside, ws) is False
    assert _is_read_only_command(_PS + "'Get-ChildItem'", ws, "") is False


def _session(ws, **kw):
    s = CodexSession(kw.pop("cid", 11), cwd=ws, **kw)
    s._out_q = asyncio.Queue()
    s.approval_timeout = 2.0
    return s


async def _drive(session, method, params, answer=False):
    from agentic.command_gates import APPROVAL_GATES, APPROVAL_RESULTS

    task = asyncio.create_task(session._resolve_approval(method, params))
    try:
        ev = await asyncio.wait_for(session._out_q.get(), timeout=0.3)
    except asyncio.TimeoutError:
        ev = None
    if ev is not None and ev.get("type") == "command_approval_needed":
        APPROVAL_RESULTS[ev["gate_id"]] = answer
        APPROVAL_GATES[ev["gate_id"]].set()
    return await asyncio.wait_for(task, timeout=2), ev


async def test_balanced_cards_a_critical_write_request(ws):
    from agentic import approval_mode
    assert approval_mode.current_mode() == "balanced"
    # A delete: critical in balanced.
    params = {"command": _PS + "'Remove-Item probe.txt'", "cwd": ws}
    decision, ev = await _drive(_session(ws), _CMD, params, answer=True)
    assert ev is not None and ev["type"] == "command_approval_needed"
    assert decision == "accept"


async def test_balanced_accepts_a_read_only_command_without_a_card(ws):
    decision, ev = await _drive(_session(ws), _CMD,
                                {"command": _PS + "'Get-ChildItem -File -Name'", "cwd": ws})
    assert (decision, ev) == ("accept", None)


@pytest.mark.parametrize("verb", ["ll", "la"])
async def test_a_wrapped_bare_listing_alias_is_routine_in_balanced(ws, verb):
    # Not a proven read (the removed step mode carded it), but balanced
    # judges it by the danger list: a listing inside the workspace runs.
    # With arguments it asks (test_codex_balanced_listing_aliases_raise_a_card).
    from providers.codex_session import _classified_command

    command = "/" + f"bin/bash -lc '{verb}'"
    assert _is_read_only_command(command, ws, ws) is False
    decision, ev = await _drive(_session(ws), _CMD, {"command": command, "cwd": ws})
    assert (decision, ev) == ("accept", None)
    assert _classified_command(command, ws, ws) == command


async def test_balanced_cards_a_read_outside_the_workspace(ws, tmp_path_factory):
    outside = str(tmp_path_factory.mktemp("outside"))
    decision, ev = await _drive(_session(ws), _CMD,
                                {"command": _PS + "'Get-ChildItem'", "cwd": outside})
    assert ev is not None and ev["type"] == "command_approval_needed"
    assert decision == "decline"


async def test_auto_mode_accepts_a_write_request_without_a_card(ws):
    from agentic import approval_mode
    approval_mode.set_mode("auto", source="test")
    params = {"command": _PS + "'Remove-Item probe.txt'", "cwd": ws}
    assert await _drive(_session(ws), _CMD, params) == ("accept", None)


async def test_side_chat_still_declines_a_read_only_command(ws):
    from agentic import approval_mode
    approval_mode.set_mode("auto", source="test")
    params = {"command": _PS + "'Get-ChildItem'", "cwd": ws}
    assert await _drive(_session(ws, read_only=True), _CMD, params) == ("decline", None)



async def _notify_codex(session, method, **params):
    await session._handle_notification({"method": method, "params": params})


def _turn_events(session):
    return [session._out_q.get_nowait() for _ in range(session._out_q.qsize())]


@pytest.mark.parametrize("status", ["blocked", "stopped"])
async def test_a_prompt_hook_becomes_a_terminal_error(ws, status):
    session = _session(ws)
    secret = "sk-canary012345678901234567890123456789"
    expected_reason = ("Hook failed. <REDACTED> Script missing. " + "x" * 350)[:300]
    await _notify_codex(session, "hook/completed", run={
        "eventName": "userPromptSubmit",
        "status": status,
        "entries": [{"text": f"Hook failed.\r\n{secret}"}, None, {"text": 9},
                    {"text": "Script missing. " + "x" * 350}],
    })
    assert session._out_q.empty()

    await _notify_codex(session, "turn/completed", turn={"status": "completed", "error": None})

    assert _turn_events(session) == [
        {"type": "error", "message": (
            f"Bir Codex hook'u mesajı engelledi: {expected_reason}"
            " ~/.codex/hooks.json dosyasını veya ilgili Codex eklentisini kontrol et."
        )},
        None,
    ]


async def test_a_blocked_prompt_without_hook_feedback_still_reports_the_block(ws):
    session = _session(ws)
    await _notify_codex(session, "hook/completed", run={
        "eventName": "userPromptSubmit", "status": "blocked", "entries": [],
    })
    await _notify_codex(session, "turn/completed", turn={"status": "completed"})

    error, sentinel = _turn_events(session)
    assert error["type"] == "error"
    assert "mesajı engelledi" in error["message"]
    assert sentinel is None


async def test_nonblocking_and_malformed_hooks_keep_the_empty_completion(ws):
    session = _session(ws)
    for run in (
        {"eventName": "sessionStart", "status": "failed", "entries": [{"text": "Startup failed"}]},
        {"eventName": "sessionStart", "status": "blocked", "entries": [{"text": "Wrong hook"}]},
        {"eventName": "userPromptSubmit", "status": "completed"},
        {"eventName": "userPromptSubmit", "status": "failed"},
        {"eventName": "userPromptSubmit", "status": ["blocked"]},
        {"eventName": "userPromptSubmit", "status": "blocked", "entries": {"text": "Invalid"}},
        "bad payload",
        None,
    ):
        await _notify_codex(session, "hook/completed", run=run)
    await session._handle_notification({"method": "hook/completed", "params": ["bad payload"]})
    await _notify_codex(session, "turn/completed", turn={"status": "completed"})

    assert _turn_events(session) == [
        {"type": "response", "content": ""},
        {"type": "done", "session_id": None},
        None,
    ]


@pytest.mark.parametrize(("turn_error", "message"), [
    ({"message": "Provider rejected the request", "additionalDetails": "Extra context"},
     "Provider rejected the request — Extra context"),
    ({"message": "Rejected", "codexErrorInfo": "serverOverloaded"},
     "Seçilen Codex modeli şu an yoğun (OpenAI tarafında kapasite dolu). "
     "Biraz sonra tekrar dene ya da başka bir modele geç (örneğin GPT-6 Sol)."),
    (None, "Codex turu başarısız oldu."),
])
async def test_failed_turn_reports_an_error(ws, turn_error, message):
    session = _session(ws)
    await _notify_codex(session, "turn/completed", turn={"status": "failed", "error": turn_error})

    assert _turn_events(session) == [{"type": "error", "message": message}, None]


@pytest.mark.parametrize("first_terminal", ["error", "turn/completed"])
async def test_partial_answer_reaches_the_chat_before_the_failure(ws, first_terminal):
    session = _session(ws)
    await _notify_codex(session, "item/completed", item={"type": "agentMessage", "text": "Partial answer"})
    error = {"message": "Connection lost"}
    turn = {"status": "failed", "error": error}
    if first_terminal == "error":
        await _notify_codex(session, "error", error=error)
    await _notify_codex(session, "turn/completed", turn=turn)
    await _notify_codex(session, "error", error=error)

    assert _turn_events(session) == [
        {"type": "response", "content": "Partial answer"},
        {"type": "error", "message": "Connection lost"},
        None,
    ]


@pytest.mark.parametrize("partial", ["", "Partial answer"])
async def test_server_interrupt_reports_an_error_only_without_an_answer(ws, partial):
    session = _session(ws)
    if partial:
        await _notify_codex(session, "item/completed", item={"type": "agentMessage", "text": partial})
    await _notify_codex(session, "turn/completed", turn={"status": "interrupted"})

    if partial:
        assert _turn_events(session) == [
            {"type": "response", "content": partial}, {"type": "done", "session_id": None}, None,
        ]
    else:
        assert _turn_events(session) == [{"type": "error", "message": "Codex turu yarıda kesti."}, None]


async def test_our_interrupt_can_complete_before_the_rpc_response(ws):
    session = _session(ws)
    session._started = True
    session.thread_id = "thread"
    session._current_turn_id = "turn"
    session._cancel_event = asyncio.Event()

    async def interrupt(method, params, timeout):
        assert method == "turn/interrupt"
        assert params == {"threadId": "thread", "turnId": "turn"}
        await _notify_codex(session, "turn/completed", turn={"id": "turn", "status": "interrupted"})
        return {"result": {}}

    session._request = AsyncMock(side_effect=interrupt)
    await session.cancel_turn()

    assert _turn_events(session) == [
        {"type": "response", "content": ""},
        {"type": "done", "session_id": "thread", "stop_reason": "cancelled",
         "stop_message": "⏹ Tur durduruldu."},
        None,
    ]


@pytest.mark.parametrize(("error", "message"), [
    ({"message": "Gateway unavailable", "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 503}},
      "additionalDetails": "Connection closed"}, "Gateway unavailable — Connection closed"),
    ({"message": "Gateway unavailable", "codexErrorInfo": "serverOverloaded"},
     "Seçilen Codex modeli şu an yoğun (OpenAI tarafında kapasite dolu). "
     "Biraz sonra tekrar dene ya da başka bir modele geç (örneğin GPT-6 Sol)."),
    ({"message": "Gateway unavailable", "codexErrorInfo": {"serverOverloaded": {}}},
     "Seçilen Codex modeli şu an yoğun (OpenAI tarafında kapasite dolu). "
     "Biraz sonra tekrar dene ya da başka bir modele geç (örneğin GPT-6 Sol)."),
])
async def test_nested_error_uses_the_server_message_and_error_info(ws, error, message):
    session = _session(ws)
    await _notify_codex(session, "error", error=error, message="Outer message")
    assert _turn_events(session) == [{"type": "error", "message": message}, None]


async def test_nested_retry_reports_status_and_keeps_the_turn_open(ws):
    session = _session(ws)
    await _notify_codex(session, "error", error={"message": "Reconnecting... 2/5"},
                        message="Outer message", willRetry=True)
    assert _turn_events(session) == [{"type": "thinking", "text": "🔁 Codex: Reconnecting... 2/5"}]

    await _notify_codex(session, "turn/completed", turn={"status": "completed"})
    assert _turn_events(session) == [
        {"type": "response", "content": ""}, {"type": "done", "session_id": None}, None,
    ]


async def test_hook_state_does_not_leak_between_turns(ws):
    session = _session(ws)
    session._started = True
    blocked_hook = {
        "eventName": "userPromptSubmit", "status": "blocked", "entries": [{"text": "Blocked first turn"}],
    }

    async def start_turn(method, params, timeout):
        assert method == "turn/start"
        turn_id = params["input"][0]["text"]
        if turn_id == "first":
            await _notify_codex(session, "hook/completed", turnId=turn_id, run=blocked_hook)
        else:
            await _notify_codex(session, "hook/completed", turnId="first", run=blocked_hook)
        await _notify_codex(session, "turn/completed", turn={"id": turn_id, "status": "completed"})
        return {"result": {"turn": {"id": turn_id}}}

    session._request = AsyncMock(side_effect=start_turn)
    async with asyncio.timeout(2):
        first = [event async for event in session.stream("first")]
        second = [event async for event in session.stream("second")]

    assert len(first) == 1 and first[0]["type"] == "error"
    assert "Blocked first turn" in first[0]["message"]
    assert second == [{"type": "response", "content": ""}, {"type": "done", "session_id": None}]


async def test_turn_start_refusal_includes_the_server_message(ws):
    session = _session(ws)
    session._started = True
    session._request = AsyncMock(return_value={"error": {"code": -32602, "message": "Thread not found"}})

    events = [event async for event in session.stream("hello")]

    assert events == [
        {"type": "error", "message": "Codex turu başlatılamadı: turn/start isteği reddedildi: Thread not found"},
    ]


@pytest.mark.parametrize(("server_message", "chat_prefix"), [
    ("Usage limit reached", "⏳ Codex kullanım hakkın dolmuş görünüyor (plan kotası)."),
    ("The model is not supported when using Codex with a ChatGPT account.",
     "Codex bu turda **gpt-6-sol** modelini hesabın için kabul etmedi."),
])
async def test_runner_rewrites_quota_and_plan_errors_from_nested_messages(
    ws, monkeypatch, server_message, chat_prefix
):
    from agentic.agent_runner import AgentRunner
    from providers import codex_session
    from providers.codex_provider import CodexProvider

    session = _session(ws)
    session._started = True

    async def start_turn(method, params, timeout):
        assert method == "turn/start"
        await _notify_codex(session, "error", turnId="turn", error={"message": server_message})
        return {"result": {"turn": {"id": "turn"}}}

    session._request = AsyncMock(side_effect=start_turn)
    manager = MagicMock()
    manager.unity_mcp_manager.is_running.return_value = False
    monkeypatch.setitem(sys.modules, "unity_ai_mcp.unity_mcp_manager", manager)
    monkeypatch.setattr(codex_session, "_SESSIONS", {})
    monkeypatch.setattr(codex_session, "get_session", lambda *args, **kwargs: session)
    monkeypatch.setattr(CodexProvider, "_write_mcp_config", lambda *args, **kwargs: None)
    runner = AgentRunner(provider_type="subscription", api_key="", model_name="gpt-6-sol",
                         workspace_path=ws, conversation_id=session.conversation_id, read_only=True)

    async with asyncio.timeout(2):
        events = [event async for event in runner._run_codex_session("hello")]

    error, = events
    assert error.type == "error"
    assert error.data["message"].startswith(chat_prefix)
    assert error.data["message"].endswith("\n\n" + server_message)


@pytest.mark.parametrize("params", [
    {"error": {"message": "Bad key KEY", "additionalDetails": "x" * 360 + " KEY"}},
    {"codexErrorInfo": {"other": "KEY"}, "padding": "x" * 200, "tail": "KEY"},
    {"error": {"message": "Retry with KEY"}, "willRetry": True},
    {"turn": {"status": "failed", "error": {"message": "Bad key KEY"}}},
])
async def test_codex_error_texts_never_show_a_secret(ws, params):
    secret = "sk-canary012345678901234567890123456789"
    filled = json.loads(json.dumps(params).replace("KEY", secret))
    session = _session(ws)
    await _notify_codex(session, "turn/completed" if "turn" in filled else "error", **filled)

    shown = json.dumps([event for event in _turn_events(session) if event])
    assert "sk-canary" not in shown
    assert "REDACTED" in shown
