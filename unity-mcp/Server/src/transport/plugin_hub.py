"""WebSocket hub for Unity plugin communication."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
import weakref
from typing import Any, ClassVar

from starlette.endpoints import WebSocketEndpoint
from starlette.websockets import WebSocket, WebSocketState

from fastmcp.server.middleware import Middleware

from core.config import config
from core.constants import API_KEY_HEADER
from core.local_auth import LOCAL_API_TOKEN_FILE_HINT, local_token_matches
from models.models import MCPResponse
from transport.plugin_registry import PluginRegistry
from transport.unity_dialog_probe import dialogs_for_project as _dialogs_for_project
from transport.unity_dialog_probe import find_unity_dialogs as _find_unity_dialogs
from services.api_key_service import ApiKeyService

from transport.models import (
    WelcomeMessage,
    RegisteredMessage,
    ExecuteCommandMessage,
    PingMessage,
    RegisterMessage,
    RegisterToolsMessage,
    PongMessage,
    CommandResultMessage,
    SessionList,
    SessionDetails,
)

logger = logging.getLogger(__name__)
_DIALOG_POLL_S = 2.0


SNIPPET_CALL_BUDGET = 235
SNIPPET_CHECK = (
    "The program may still be running in Unity. Do not resend it. "
    "When the Editor responds, check execute_code with action=get_history and inspect the scene or Console."
)
_DIALOG_ACTION = "Answer it with unity_dialog (action press) or ask the user to close it."


def runs_snippet(command_type: str, params: dict[str, Any]) -> bool:
    if command_type == "batch_execute":
        commands = params.get("commands")
        return isinstance(commands, list) and any(
            isinstance(row, dict)
            and row.get("tool") == "execute_code"
            and runs_snippet("execute_code", row.get("params") or {})
            for row in commands
        )
    if command_type != "execute_code":
        return False
    action = params.get("action") if isinstance(params, dict) else None
    return action is None or isinstance(action, str) and action.lower() in ("execute", "replay")


def snippet_reply_unknown(detail: str, hint: str | None = None) -> dict[str, Any]:
    message = detail if SNIPPET_CHECK in detail else f"{detail} {SNIPPET_CHECK}".strip()
    return MCPResponse(
        success=False, message=message, error=message,
        data={"reason": "execute_code_reply_unknown"}, hint=hint,
    ).model_dump()


def snippet_timed_out(command_type: str, error: str) -> bool:
    return error.startswith((
        f"Command '{command_type}' timed out",
        "Command processing timed out",
        "TimeoutError",
    ))


def _dialog_name(titles: list[str], dialogs: list[dict]) -> str:
    name = f'a dialog "{titles[0]}"' if titles[0] else "a dialog"
    first = next((dialog for dialog in dialogs if dialog["title"] == titles[0]), None)
    if first and first["buttons"]:
        name += f" (buttons: {', '.join(first['buttons'])})"
    return name


def _scoped_dialogs(project_name: str | None) -> list[dict]:
    # In remote-hosted mode, the server machine is not the caller's machine.
    if config.http_remote_hosted:
        return []
    return _dialogs_for_project(_find_unity_dialogs(), project_name)


# ---------- MCP session tracking ----------
# FastMCP does not expose its active client connections, and tools/list_changed
# has to reach the ones already connected when Unity changes its tool set. A
# FastMCP middleware records every connection that has a standing channel for
# server-initiated messages, as it sends its first message.
#
# This used to be a monkeypatch of fastmcp.server.low_level.MiddlewareServerSession
# .__aenter__, which FastMCP 4 removed: SDK 2 builds a ServerSession per
# request, and the P1 spike (25 Sep 2026) crashed at startup on that import.
# The long-lived object is now the session's Connection; in SDK 1 it is the
# ServerSession itself. Both expose send_tool_list_changed().
_active_mcp_sessions: weakref.WeakSet = weakref.WeakSet()


def _notification_target(session: Any) -> Any | None:
    """What to send list_changed to for this session, or None if nothing can carry it."""
    # SDK 2: `_connection` is the only handle on the Connection; there is no
    # public accessor on ServerSession.
    connection = getattr(session, "_connection", None)
    if connection is None:
        # SDK 1: the ServerSession lives as long as the client connection.
        return session if hasattr(session, "send_tool_list_changed") else None
    # A 2026-07-28 connection without a standalone stream would drop it anyway.
    if not getattr(connection, "has_standalone_channel", False):
        return None
    return connection


class McpSessionTrackingMiddleware(Middleware):
    """Remembers the connections tools/list_changed can be sent to."""

    async def on_message(self, context, call_next):
        try:
            ctx = context.fastmcp_context
            session = ctx.session if ctx is not None else None
            target = _notification_target(session) if session is not None else None
            if target is not None:
                _active_mcp_sessions.add(target)
        except Exception:
            logger.debug("MCP session tracking failed", exc_info=True)
        return await call_next(context)


class PluginDisconnectedError(RuntimeError):
    """Raised when a plugin WebSocket disconnects while commands are in flight."""


class NoUnitySessionError(RuntimeError):
    """Raised when no Unity plugins are available."""


class InstanceSelectionRequiredError(RuntimeError):
    """Raised when the caller must explicitly select a Unity instance."""

    _HOW_TO_SELECT = (
        "Pass unity_instance=<Name@hash> on the tool call, or connect with "
        "?instance=<Name@hash> on the MCP URL (or the X-Unity-Instance header). "
        "Read mcpforunity://instances for the available Name@hash values."
    )
    _SELECTION_REQUIRED = "Unity instance selection is required. " + _HOW_TO_SELECT
    _MULTIPLE_INSTANCES = "Multiple Unity instances are connected. " + _HOW_TO_SELECT

    def __init__(self, message: str | None = None):
        super().__init__(message or self._SELECTION_REQUIRED)


class PluginHub(WebSocketEndpoint):
    """Manages persistent WebSocket connections to Unity plugins."""

    encoding = "json"
    KEEP_ALIVE_INTERVAL = 15
    SERVER_TIMEOUT = 30
    COMMAND_TIMEOUT = 30
    # Server-side ping interval (seconds) - how often to send pings to Unity
    PING_INTERVAL = 10
    # Max time (seconds) to wait for pong before considering connection dead
    PING_TIMEOUT = 20
    # Timeout (seconds) for fast-fail commands like ping/read_console/get_editor_state.
    # Keep short so MCP clients aren't blocked during Unity compilation/reload/unfocused throttling.
    FAST_FAIL_TIMEOUT = 2.0
    # Fast-path commands should never block the client for long; return a retry hint instead.
    # This helps avoid the Cursor-side ~30s tool-call timeout when Unity is compiling/reloading
    # or is throttled while unfocused.
    _FAST_FAIL_COMMANDS: set[str] = {
        "read_console", "get_editor_state", "get_compile_status", "ping"}

    _registry: PluginRegistry | None = None
    _connections: dict[str, WebSocket] = {}
    # command_id -> future and session id
    _pending: dict[str, dict[str, Any]] = {}
    _lock: asyncio.Lock | None = None
    _loop: asyncio.AbstractEventLoop | None = None
    # session_id -> last pong timestamp (monotonic)
    _last_pong: ClassVar[dict[str, float]] = {}
    # session_id -> ping task
    _ping_tasks: ClassVar[dict[str, asyncio.Task]] = {}

    @classmethod
    def configure(
        cls,
        registry: PluginRegistry,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        cls._registry = registry
        cls._loop = loop or asyncio.get_running_loop()
        # Ensure coordination primitives are bound to the configured loop
        cls._lock = asyncio.Lock()

    @classmethod
    def is_configured(cls) -> bool:
        return cls._registry is not None and cls._lock is not None

    async def on_connect(self, websocket: WebSocket) -> None:
        # Validate API key in remote-hosted mode (fail closed)
        if config.http_remote_hosted:
            if not ApiKeyService.is_initialized():
                logger.debug(
                    "WebSocket connection rejected: auth service not initialized")
                await websocket.close(code=1013, reason="Try again later")
                return

            api_key = websocket.headers.get(API_KEY_HEADER)

            if not api_key:
                logger.debug("WebSocket connection rejected: API key required")
                await websocket.close(code=4401, reason="API key required")
                return

            service = ApiKeyService.get_instance()
            result = await service.validate(api_key)

            if not result.valid:
                # Transient auth failures are retryable (1013)
                if result.error and any(
                    indicator in result.error.lower()
                    for indicator in ("unavailable", "timeout", "service error")
                ):
                    logger.debug(
                        "WebSocket connection rejected: auth service unavailable")
                    await websocket.close(code=1013, reason="Try again later")
                    return

                logger.debug("WebSocket connection rejected: invalid API key")
                await websocket.close(code=4403, reason="Invalid API key")
                return

            # Both valid and user_id must be present to accept
            if not result.user_id:
                logger.debug(
                    "WebSocket connection rejected: validated key missing user_id")
                await websocket.close(code=4403, reason="Invalid API key")
                return

            # Store user_id in websocket state for later use during registration
            websocket.state.user_id = result.user_id
            websocket.state.api_key_metadata = result.metadata
        else:
            # Local mode. This listener answers every process running as this
            # user, and whatever connects is treated as a Unity Editor: it can
            # `register` itself into the instance registry and `register_tools`
            # to put arbitrary tool definitions in front of the user's AI
            # clients, which will then see and call them. That is the same class
            # of authority the /api routes and the MCP transport hold, so it
            # takes the same shared secret.
            #
            # Fail closed. An Editor package older than this gate sends no header
            # and will not connect -- deliberately: the alternative (accept it
            # and warn) leaves exactly the hole this closes, and a warning in the
            # server log is not a control. The message below is the user's only
            # signal, so it names the fix rather than the symptom.
            if not local_token_matches(websocket.headers.get(API_KEY_HEADER)):
                logger.warning(
                    "Rejected a plugin WebSocket: missing or invalid %s header. "
                    "Update the MCP for Unity Editor package -- it reads the shared "
                    "secret from %s and sends it on the WebSocket handshake.",
                    API_KEY_HEADER, LOCAL_API_TOKEN_FILE_HINT,
                )
                await websocket.close(code=4401, reason="API key required")
                return

        await websocket.accept()
        msg = WelcomeMessage(
            serverTimeout=self.SERVER_TIMEOUT,
            keepAliveInterval=self.KEEP_ALIVE_INTERVAL,
        )
        await websocket.send_json(msg.model_dump())

    async def on_receive(self, websocket: WebSocket, data: Any) -> None:
        if not isinstance(data, dict):
            logger.warning(f"Received non-object payload from plugin: {data}")
            return

        message_type = data.get("type")
        try:
            if message_type == "register":
                await self._handle_register(websocket, RegisterMessage(**data))
            elif message_type == "register_tools":
                await self._handle_register_tools(websocket, RegisterToolsMessage(**data))
            elif message_type == "pong":
                await self._handle_pong(PongMessage(**data))
            elif message_type == "command_result":
                await self._handle_command_result(CommandResultMessage(**data))
            else:
                logger.debug(f"Ignoring plugin message: {data}")
        except Exception as e:
            logger.error(f"Error handling message type {message_type}: {e}")

    async def on_disconnect(self, websocket: WebSocket, close_code: int) -> None:
        cls = type(self)
        lock = cls._lock
        if lock is None:
            return
        async with lock:
            session_id = next(
                (sid for sid, ws in cls._connections.items() if ws is websocket), None)
            if session_id:
                cls._connections.pop(session_id, None)
                # Stop the ping loop for this session
                ping_task = cls._ping_tasks.pop(session_id, None)
                if ping_task and not ping_task.done():
                    ping_task.cancel()
                # Clean up last pong tracking
                cls._last_pong.pop(session_id, None)
                # Fail-fast any in-flight commands for this session to avoid waiting for COMMAND_TIMEOUT.
                pending_ids = [
                    command_id
                    for command_id, entry in cls._pending.items()
                    if entry.get("session_id") == session_id
                ]
                if pending_ids:
                    logger.debug(f"Cancelling {len(pending_ids)} pending commands for disconnected session")
                for command_id in pending_ids:
                    entry = cls._pending.pop(command_id, None)
                    future = entry.get("future") if isinstance(
                        entry, dict) else None
                    if future and not future.done():
                        future.set_exception(
                            PluginDisconnectedError(
                                f"Unity plugin session {session_id} disconnected while awaiting command_result"
                            )
                        )
                if cls._registry:
                    await cls._registry.unregister(session_id)
                logger.info(
                    f"Plugin session {session_id} disconnected ({close_code})")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    @classmethod
    def _unanswered_snippets(cls, session_id: str) -> set[asyncio.Future]:
        return {
            entry["future"] for entry in cls._pending.values()
            if entry["session_id"] == session_id and entry.get("snippet") and not entry["future"].done()
        }

    @classmethod
    async def send_command(cls, session_id: str, command_type: str, params: dict[str, Any]) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        started = loop.time()
        websocket = await cls._get_connection(session_id)
        session = await cls._registry.get_session(session_id) if cls._registry else None
        project_name = session.project_name if session else None
        if cls._connections.get(session_id) is not websocket:
            return cls._unavailable_retry_response("stale_connection")

        snippet = runs_snippet(command_type, params)
        quick = command_type in cls._FAST_FAIL_COMMANDS
        unity_timeout_s = float(cls.FAST_FAIL_TIMEOUT if quick else cls.COMMAND_TIMEOUT)
        server_wait_s = unity_timeout_s
        if not quick:
            requested = params.get("timeout_seconds")
            if requested is None:
                requested = params.get("timeoutSeconds")
            if requested is not None:
                try:
                    requested_s = max(1.0, min(float(requested), 60.0 * 60.0))
                except (TypeError, ValueError):
                    pass
                else:
                    unity_timeout_s = max(unity_timeout_s, requested_s)
                    server_wait_s = max(server_wait_s, requested_s + 5.0)

        earlier = cls._unanswered_snippets(session_id)
        # Snapshot just the preceding snippets. Dispatch is immediate; only the reply clock pauses.
        cap = started + SNIPPET_CALL_BUDGET if snippet or (earlier and not quick) else float("inf")
        paused = bool(earlier) and not quick
        deadline = cap if paused else min(cap, started + server_wait_s)
        command_id = str(uuid.uuid4())
        future = loop.create_future()
        msg = ExecuteCommandMessage(id=command_id, name=command_type, params=params, timeout=unity_timeout_s)
        cls._pending[command_id] = {"future": future, "session_id": session_id, "snippet": snippet}

        def forget() -> None:
            cls._pending.pop(command_id, None)
            if future.done() and not future.cancelled():
                future.exception()

        write = asyncio.create_task(websocket.send_json(msg.model_dump()))
        wait_for_write = {write}
        retain_reply = False

        def may_have_sent() -> bool:
            return not write.cancelled() and (not write.done() or write.exception() is None)
        try:
            dialog_seen = False
            while True:
                if future.done():
                    result = future.result()
                    if snippet and isinstance(result, dict) and (
                        result.get("success") is False or result.get("status") == "error"
                    ):
                        error = result.get("error") or result.get("message")
                        if isinstance(error, str) and snippet_timed_out(command_type, error):
                            return snippet_reply_unknown(error)
                    return result
                earlier = {reply for reply in earlier if not reply.done()}
                if paused and not earlier:
                    paused = False
                    deadline = min(cap, loop.time() + server_wait_s)
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                if write.done():
                    try:
                        write.result()
                    except Exception as exc:
                        if snippet:
                            return snippet_reply_unknown(f"Unity command write failed: {exc or type(exc).__name__}.")
                        raise
                    wait_for_write.clear()

                # A blocked predecessor or a stalled send still wakes on a reply, failure or deadline.
                poll_dialog = not paused and not wait_for_write and not (quick and earlier)
                watching = {future} | wait_for_write
                if paused:
                    watching.update(earlier)
                wait = min(_DIALOG_POLL_S, remaining) if poll_dialog else remaining
                ready, _ = await asyncio.wait(watching, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
                if ready or not poll_dialog or loop.time() >= deadline:
                    continue
                dialogs = await asyncio.wait_for(
                    asyncio.to_thread(_scoped_dialogs, project_name), timeout=max(0, deadline - loop.time())
                )
                titles = list(dict.fromkeys(dialog["title"] for dialog in dialogs))
                if future.done():
                    continue
                if titles and dialog_seen:
                    dialog = f"Unity is showing {_dialog_name(titles, dialogs)} that blocks the editor."
                    if snippet:
                        retain_reply = True
                        return snippet_reply_unknown(f"{dialog} {_DIALOG_ACTION}", hint="user_action")
                    return MCPResponse(
                        success=False,
                        error=(
                            f"Unity is showing {_dialog_name(titles, dialogs)} that blocks the editor, so "
                            f"'{command_type}' is waiting in Unity's queue and will run as soon as the dialog closes. "
                            "Answer it with unity_dialog (action press) or ask the user to close it; "
                            f"do not resend '{command_type}', check its effect after the dialog is closed."
                        ),
                        hint="user_action",
                    ).model_dump()
                dialog_seen = bool(titles)
        except asyncio.CancelledError:
            retain_reply = snippet and may_have_sent()
            raise
        except (PluginDisconnectedError, asyncio.TimeoutError) as exc:
            disconnected = isinstance(exc, PluginDisconnectedError)
            error = str(exc) if disconnected else f"Unity did not respond to '{command_type}' within {server_wait_s:.1f}s."
            if snippet:
                retain_reply = not disconnected and may_have_sent()
                detail = error if disconnected else f"Timed out waiting for Unity to answer '{command_type}'."
                return snippet_reply_unknown(detail)
            if not disconnected:
                future.cancel()
            if not disconnected and any(not reply.done() for reply in earlier):
                message = "This Unity Editor is busy with a snippet. Wait for it to finish."
                if not quick:
                    message += f" '{command_type}' is already queued behind it, so check its effect before resending."
                return MCPResponse(
                    success=False, message=message, error=message, data={"reason": "execute_code_busy"}
                ).model_dump()
            dialogs = await asyncio.to_thread(_scoped_dialogs, project_name)
            titles = list(dict.fromkeys(dialog["title"] for dialog in dialogs))
            if not disconnected and (quick or titles):
                error = error.removesuffix(".") + "; please retry"
            if titles:
                error += (
                    f" Unity is showing {_dialog_name(titles, dialogs)} that blocks the editor; "
                    f"'{command_type}' may still run once it closes, so check its effect before resending. "
                    f"{_DIALOG_ACTION}"
                )
            if disconnected or quick or titles:
                return MCPResponse(success=False, error=error, hint="user_action" if titles else "retry").model_dump()
            raise
        finally:
            if retain_reply and not future.done() and loop.time() < cap:
                # The caller's reply clock can end while Unity still owns the command.
                expiration = loop.call_at(cap, future.cancel)

                def finish(_: asyncio.Future) -> None:
                    expiration.cancel()
                    forget()

                future.add_done_callback(finish)
            else:
                if snippet and not future.done():
                    future.cancel()
                forget()
            if not write.done():
                write.cancel()
            # Observe possible write failures even if a reply or disconnect arrived first.
            await asyncio.gather(write, return_exceptions=True)

    @classmethod
    async def get_sessions(cls, user_id: str | None = None) -> SessionList:
        """Get all active plugin sessions.

        Args:
            user_id: If provided (remote-hosted mode), only return sessions for this user.
        """
        if cls._registry is None:
            return SessionList(sessions={})
        sessions = await cls._registry.list_sessions(user_id=user_id)
        return SessionList(
            sessions={
                session_id: SessionDetails(
                    project=session.project_name,
                    hash=session.project_hash,
                    unity_version=session.unity_version,
                    connected_at=session.connected_at.isoformat(),
                )
                for session_id, session in sessions.items()
            }
        )

    @classmethod
    async def get_project_path(
        cls,
        project_hash: str | None,
        user_id: str | None = None,
    ) -> str | None:
        """Return the registered project root for a hash or the sole session."""
        if cls._registry is None:
            return None
        sessions = await cls._registry.list_sessions(user_id=user_id)
        if project_hash is None:
            if len(sessions) == 1:
                return next(iter(sessions.values())).project_path or None
            return None
        for session in sessions.values():
            if session.project_hash == project_hash:
                return session.project_path or None
        return None

    @classmethod
    async def session_project_paths(cls, user_id: str | None = None) -> dict[str, str]:
        """Return {session_id: registered project root} (empty string when unknown)."""
        if cls._registry is None:
            return {}
        sessions = await cls._registry.list_sessions(user_id=user_id)
        return {sid: session.project_path or "" for sid, session in sessions.items()}

    @classmethod
    async def get_tools_for_project(
        cls,
        project_hash: str,
        user_id: str | None = None,
    ) -> list[Any]:
        """Retrieve tools registered for an active project hash."""
        if cls._registry is None:
            return []

        session_id = await cls._registry.get_session_id_by_hash(project_hash, user_id=user_id)
        if not session_id:
            return []

        session = await cls._registry.get_session(session_id)
        if not session:
            return []

        return list(session.tools.values())

    @classmethod
    async def get_tool_definition(
        cls,
        project_hash: str,
        tool_name: str,
        user_id: str | None = None,
    ) -> Any | None:
        """Retrieve a specific tool definition for an active project hash."""
        if cls._registry is None:
            return None

        session_id = await cls._registry.get_session_id_by_hash(project_hash, user_id=user_id)
        if not session_id:
            return None

        session = await cls._registry.get_session(session_id)
        if not session:
            return None

        return session.tools.get(tool_name)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    async def _handle_register(self, websocket: WebSocket, payload: RegisterMessage) -> None:
        cls = type(self)
        registry = cls._registry
        lock = cls._lock
        if registry is None or lock is None:
            await websocket.close(code=1011)
            raise RuntimeError("PluginHub not configured")

        project_name = payload.project_name
        project_hash = payload.project_hash
        unity_version = payload.unity_version
        project_path = payload.project_path

        if not project_hash:
            await websocket.close(code=4400)
            raise ValueError(
                "Plugin registration missing project_hash")

        # Get user_id from websocket state (set during API key validation)
        user_id = getattr(websocket.state, "user_id", None)

        session_id = str(uuid.uuid4())
        # Inform the plugin of its assigned session ID
        response = RegisteredMessage(session_id=session_id)
        await websocket.send_json(response.model_dump())

        session, evicted_session_id = await registry.register(session_id, project_name, project_hash, unity_version, project_path, user_id=user_id)
        evicted_ws = None
        async with lock:
            # Clean up the evicted session's connection, ping loop, and pending commands
            # so they don't linger as orphans after a domain-reload reconnection race.
            if evicted_session_id:
                evicted_ws = cls._connections.pop(evicted_session_id, None)
                old_ping = cls._ping_tasks.pop(evicted_session_id, None)
                if old_ping and not old_ping.done():
                    old_ping.cancel()
                cls._last_pong.pop(evicted_session_id, None)
                cancelled_commands = []
                for command_id, entry in list(cls._pending.items()):
                    if entry.get("session_id") == evicted_session_id:
                        future = entry.get("future")
                        if future and not future.done():
                            future.set_exception(
                                PluginDisconnectedError(
                                    f"Unity plugin session {evicted_session_id} superseded by {session_id}"
                                )
                            )
                            cancelled_commands.append(command_id)
                        cls._pending.pop(command_id, None)
                if cancelled_commands:
                    logger.info(
                        "Evicted session %s: cancelled pending commands %s",
                        evicted_session_id,
                        cancelled_commands,
                    )
                logger.info(f"Evicted previous session {evicted_session_id} for same instance")

            cls._connections[session.session_id] = websocket
            # Initialize last pong time and start ping loop for this session
            cls._last_pong[session_id] = time.monotonic()
            # Cancel any existing ping task for this session (shouldn't happen, but be safe)
            old_task = cls._ping_tasks.pop(session_id, None)
            if old_task and not old_task.done():
                old_task.cancel()
            # Start the server-side ping loop
            ping_task = asyncio.create_task(cls._ping_loop(session_id, websocket))
            cls._ping_tasks[session_id] = ping_task

        # Close evicted WebSocket outside the lock to avoid blocking
        if evicted_ws is not None:
            try:
                await evicted_ws.close(code=1001)
            except Exception:
                logger.debug(
                    "Failed to close evicted WebSocket for session %s",
                    evicted_session_id,
                    exc_info=True,
                )

        if user_id:
            logger.info(f"Plugin registered: {project_name} ({project_hash}) for user {user_id}")
        else:
            logger.info(f"Plugin registered: {project_name} ({project_hash})")

    async def _handle_register_tools(self, websocket: WebSocket, payload: RegisterToolsMessage) -> None:
        cls = type(self)
        registry = cls._registry
        lock = cls._lock
        if registry is None or lock is None:
            return

        # Find session_id for this websocket
        async with lock:
            session_id = next(
                (sid for sid, ws in cls._connections.items() if ws is websocket), None)

        if not session_id:
            logger.warning("Received register_tools from unknown connection")
            return

        await registry.register_tools_for_session(session_id, payload.tools)
        logger.info(
            f"Registered {len(payload.tools)} tools for session {session_id}")

        # Sync the server-level group state so new MCP client sessions
        # (e.g. new Claude Code conversations) see the correct tool set.
        self._sync_server_tool_visibility(payload.tools)

        # Notify any already-connected MCP clients (e.g. CC over stdio) that
        # the tool list has changed so they re-fetch.
        await cls._notify_mcp_tool_list_changed()

        try:
            from services.custom_tool_service import CustomToolService

            service = CustomToolService.get_instance()
            service.register_global_tools(payload.tools)
        except RuntimeError as exc:
            logger.debug(
                "Skipping global custom tool registration: CustomToolService not initialized yet (%s)",
                exc,
            )
        except Exception as exc:
            logger.warning(
                "Unexpected error during global custom tool registration; "
                "custom tools may not be available globally",
                exc_info=exc,
            )

    @classmethod
    def _sync_server_tool_visibility(cls, registered_tools: list) -> None:
        """Mirror Unity's enabled tool groups into the server-level group state.

        When Unity sends ``register_tools``, some groups may have been toggled
        on/off via the Unity Editor GUI. A group counts as enabled when Unity
        registered at least one of its tools. The state is read per request by
        ``transport.tool_profiles``; every call replaces it wholesale, so a
        group Unity stopped registering is disabled again.
        """
        try:
            from services.registry import get_group_tool_names, TOOL_GROUPS
            from transport.tool_profiles import set_server_enabled_groups

            registered_names: set[str] = set()
            for tool in registered_tools:
                name = getattr(tool, "name", None) if not isinstance(tool, dict) else tool.get("name")
                if isinstance(name, str) and name:
                    registered_names.add(name)

            group_tools = get_group_tool_names()
            enabled_groups = [
                group_name for group_name in sorted(TOOL_GROUPS.keys())
                if any(n in registered_names for n in group_tools.get(group_name, []))
            ]
            disabled_groups = [g for g in sorted(TOOL_GROUPS.keys()) if g not in enabled_groups]
            set_server_enabled_groups(enabled_groups)
            logger.info(
                "Server-level tool groups synced from Unity: enabled=[%s], disabled=[%s]",
                ", ".join(enabled_groups),
                ", ".join(disabled_groups),
            )
        except Exception:
            logger.debug(
                "Failed to sync server-level tool visibility",
                exc_info=True,
            )

    @classmethod
    async def _notify_mcp_tool_list_changed(cls) -> None:
        """Send ``tools/list_changed`` to every connected MCP client session.

        After server-level tool visibility is updated (e.g. when Unity reports
        its registered tools), existing MCP clients (especially stdio-based
        ones like Claude Code) must be told to re-fetch the tool list.
        Nothing else pushes that notification.
        """
        sessions = list(_active_mcp_sessions)
        if not sessions:
            return
        for session in sessions:
            try:
                await session.send_tool_list_changed()
            except Exception:
                logger.debug(
                    "Failed to notify MCP session of tool list change",
                    exc_info=True,
                )
        logger.info(
            "Sent tools/list_changed notification to %d MCP session(s)",
            len(sessions),
        )

    async def _handle_command_result(self, payload: CommandResultMessage) -> None:
        cls = type(self)
        lock = cls._lock
        if lock is None:
            return
        command_id = payload.id
        result = payload.result

        if not command_id:
            logger.warning(f"Command result missing id: {payload}")
            return

        async with lock:
            entry = cls._pending.get(command_id)
        future = entry.get("future") if isinstance(entry, dict) else None
        if future and not future.done():
            future.set_result(result)

    async def _handle_pong(self, payload: PongMessage) -> None:
        cls = type(self)
        registry = cls._registry
        lock = cls._lock
        if registry is None:
            return
        session_id = payload.session_id
        if session_id:
            await registry.touch(session_id)
            # Record last pong time for staleness detection (under lock for consistency)
            if lock is not None:
                async with lock:
                    cls._last_pong[session_id] = time.monotonic()

    @classmethod
    async def _ping_loop(cls, session_id: str, websocket: WebSocket) -> None:
        """Server-initiated ping loop to detect dead connections.

        Sends periodic pings to the Unity client. If no pong is received within
        PING_TIMEOUT seconds, the connection is considered dead and closed.
        This helps detect connections that die silently (e.g., Windows OSError 64).
        """
        logger.debug(f"[Ping] Starting ping loop for session {session_id}")
        try:
            while True:
                await asyncio.sleep(cls.PING_INTERVAL)

                # Check if we're still supposed to be running and get last pong time (under lock)
                lock = cls._lock
                if lock is None:
                    break
                async with lock:
                    if session_id not in cls._connections:
                        logger.debug(f"[Ping] Session {session_id} no longer in connections, stopping ping loop")
                        break
                    # Read last pong time under lock for consistency
                    last_pong = cls._last_pong.get(session_id, 0)

                # Check staleness: has it been too long since we got a pong?
                elapsed = time.monotonic() - last_pong
                if elapsed > cls.PING_TIMEOUT:
                    logger.warning(
                        f"[Ping] Session {session_id} stale: no pong for {elapsed:.1f}s "
                        f"(timeout={cls.PING_TIMEOUT}s). Closing connection."
                    )
                    try:
                        await websocket.close(code=1001)  # Going away
                    except Exception as close_ex:
                        logger.debug(f"[Ping] Error closing stale websocket: {close_ex}")
                    break

                # Send a ping to the client
                try:
                    ping_msg = PingMessage()
                    await websocket.send_json(ping_msg.model_dump())
                    logger.debug(f"[Ping] Sent ping to session {session_id}")
                except Exception as send_ex:
                    # Send failed - connection is dead
                    logger.warning(
                        f"[Ping] Failed to send ping to session {session_id}: {send_ex}. "
                        "Connection likely dead."
                    )
                    try:
                        await websocket.close(code=1006)  # Abnormal closure
                    except Exception:
                        pass
                    break

        except asyncio.CancelledError:
            logger.debug(f"[Ping] Ping loop cancelled for session {session_id}")
        except Exception as ex:
            logger.warning(f"[Ping] Ping loop error for session {session_id}: {ex}")
        finally:
            logger.debug(f"[Ping] Ping loop ended for session {session_id}")

    @classmethod
    async def _get_connection(cls, session_id: str) -> WebSocket:
        lock = cls._lock
        if lock is None:
            raise RuntimeError("PluginHub not configured")
        async with lock:
            websocket = cls._connections.get(session_id)
        if websocket is None:
            raise RuntimeError(f"Plugin session {session_id} not connected")
        return websocket

    @classmethod
    async def _evict_connection(cls, session_id: str, reason: str) -> None:
        """Drop a stale session from in-memory maps and registry."""
        lock = cls._lock
        if lock is None:
            return

        websocket: WebSocket | None = None
        ping_task: asyncio.Task | None = None
        pending_futures: list[asyncio.Future] = []
        async with lock:
            websocket = cls._connections.pop(session_id, None)
            ping_task = cls._ping_tasks.pop(session_id, None)
            cls._last_pong.pop(session_id, None)
            keys_to_remove: list[object] = []
            for key, entry in list(cls._pending.items()):
                if entry.get("session_id") == session_id:
                    future = entry.get("future")
                    if future and not future.done():
                        pending_futures.append(future)
                    keys_to_remove.append(key)
            for key in keys_to_remove:
                cls._pending.pop(key, None)

        if ping_task is not None and not ping_task.done():
            ping_task.cancel()

        for future in pending_futures:
            if not future.done():
                future.set_exception(
                    PluginDisconnectedError(
                        f"Unity plugin session {session_id} disconnected while awaiting command_result"
                    )
                )

        if websocket is not None:
            try:
                await websocket.close(code=1001)
            except Exception as close_ex:
                logger.debug("Error closing evicted WebSocket for session %s: %s", session_id, close_ex)

        if cls._registry is not None:
            try:
                await cls._registry.unregister(session_id)
            except Exception:
                logger.debug(
                    "Failed to unregister evicted plugin session %s",
                    session_id,
                    exc_info=True,
                )

        logger.debug("Evicted plugin session %s (%s)", session_id, reason)

    @classmethod
    async def _ensure_live_connection(cls, session_id: str) -> bool:
        """Best-effort pre-send liveness check for a plugin WebSocket."""
        try:
            websocket = await cls._get_connection(session_id)
        except RuntimeError:
            await cls._evict_connection(session_id, "missing_websocket")
            return False

        if (
            websocket.client_state == WebSocketState.CONNECTED
            and websocket.application_state == WebSocketState.CONNECTED
        ):
            return True

        logger.debug(
            "Detected stale plugin connection before send: session=%s app_state=%s client_state=%s",
            session_id,
            websocket.application_state,
            websocket.client_state,
        )
        await cls._evict_connection(session_id, "stale_websocket_state")
        return False

    @staticmethod
    def _unavailable_retry_response(reason: str = "no_unity_session") -> dict[str, Any]:
        return MCPResponse(
            success=False,
            error="Unity session not available; please retry",
            hint="retry",
            data={"reason": reason, "retry_after_ms": 250},
        ).model_dump()

    # ------------------------------------------------------------------
    # Session resolution helpers
    # ------------------------------------------------------------------
    @classmethod
    def session_wait_budget(cls) -> float:
        """Seconds to wait for a plugin session to (re)connect.

        Configurable via UNITY_MCP_SESSION_RESOLVE_MAX_WAIT_S (default 20.0),
        clamped to [0, 20] so a misconfiguration cannot cause excessive waits.
        """
        try:
            max_wait_s = float(
                os.environ.get("UNITY_MCP_SESSION_RESOLVE_MAX_WAIT_S", "20.0"))
        except ValueError as e:
            raw_val = os.environ.get(
                "UNITY_MCP_SESSION_RESOLVE_MAX_WAIT_S", "20.0")
            logger.warning(
                "Invalid UNITY_MCP_SESSION_RESOLVE_MAX_WAIT_S=%r, using default 20.0: %s",
                raw_val, e)
            max_wait_s = 20.0
        return max(0.0, min(max_wait_s, 20.0))

    @classmethod
    async def _resolve_session_id(
        cls,
        unity_instance: str | None,
        user_id: str | None = None,
        retry_on_reload: bool = True,
    ) -> str:
        """Resolve a project hash (Unity instance id) to an active plugin session.

        During Unity domain reloads the plugin's WebSocket session is torn down
        and reconnected shortly afterwards. Instead of failing immediately when
        no sessions are available, we wait for a bounded period for a plugin
        to reconnect so in-flight MCP calls can succeed transparently.

        Args:
            unity_instance: Target instance (Name@hash or hash)
            user_id: User ID from API key validation (for remote-hosted mode session isolation)
            retry_on_reload: If False, do not wait for reconnects when no session is present.
        """
        if cls._registry is None:
            raise RuntimeError("Plugin registry not configured")

        # Bound waiting for Unity sessions. Default to 20s to handle domain reloads
        # (which can take 10-20s after test runs or script changes).
        #
        # NOTE: This wait can impact agentic workflows where domain reloads happen
        # frequently (e.g., after test runs, script compilation). The 20s default
        # balances handling slow reloads vs. avoiding unnecessary delays.
        #
        # TODO: Make this more deterministic by detecting Unity's actual reload state
        # (e.g., via status file, heartbeat, or explicit "reloading" signal from Unity)
        # rather than blindly waiting up to 20s. See Issue #657.
        max_wait_s = cls.session_wait_budget()
        if not retry_on_reload:
            max_wait_s = 0.0
        retry_ms = float(getattr(config, "reload_retry_ms", 250))
        sleep_seconds = max(0.05, min(0.25, retry_ms / 1000.0))

        # Allow callers to provide either just the hash or Name@hash
        target_hash: str | None = None
        if unity_instance:
            if "@" in unity_instance:
                _, _, suffix = unity_instance.rpartition("@")
                target_hash = suffix or None
            else:
                target_hash = unity_instance

        async def _try_once() -> tuple[str | None, int, bool]:
            explicit_required = config.http_remote_hosted
            # Prefer a specific Unity instance if one was requested
            if target_hash:
                # In remote-hosted mode with user_id, use user-scoped lookup
                if config.http_remote_hosted and user_id:
                    session_id = await cls._registry.get_session_id_by_hash(target_hash, user_id)
                    sessions = await cls._registry.list_sessions(user_id=user_id)
                else:
                    session_id = await cls._registry.get_session_id_by_hash(target_hash)
                    sessions = await cls._registry.list_sessions(user_id=user_id)
                return session_id, len(sessions), explicit_required

            # No target provided: determine if we can auto-select
            # In remote-hosted mode, filter sessions by user_id
            sessions = await cls._registry.list_sessions(user_id=user_id)
            count = len(sessions)
            if count == 0:
                return None, count, explicit_required
            if explicit_required:
                return None, count, explicit_required
            if count == 1:
                return next(iter(sessions.keys())), count, explicit_required
            # Multiple sessions but no explicit target is ambiguous
            return None, count, explicit_required

        session_id, session_count, explicit_required = await _try_once()
        if session_id is None and explicit_required and not target_hash and session_count > 0:
            raise InstanceSelectionRequiredError()
        deadline = time.monotonic() + max_wait_s
        wait_started = None

        # If there is no active plugin yet (e.g., Unity starting up or reloading),
        # wait politely for a session to appear before surfacing an error.
        while session_id is None and time.monotonic() < deadline:
            if not target_hash and session_count > 1:
                raise InstanceSelectionRequiredError(
                    InstanceSelectionRequiredError._MULTIPLE_INSTANCES)
            if session_id is None and explicit_required and not target_hash and session_count > 0:
                raise InstanceSelectionRequiredError()
            if wait_started is None:
                wait_started = time.monotonic()
                logger.debug(
                    "No plugin session available (instance=%s); waiting up to %.2fs",
                    unity_instance or "default",
                    max_wait_s,
                )
            await asyncio.sleep(sleep_seconds)
            session_id, session_count, explicit_required = await _try_once()

        if session_id is not None and wait_started is not None:
            logger.debug(
                "Plugin session restored after %.3fs (instance=%s)",
                time.monotonic() - wait_started,
                unity_instance or "default",
            )
        if session_id is None and not target_hash and session_count > 1:
            raise InstanceSelectionRequiredError(
                InstanceSelectionRequiredError._MULTIPLE_INSTANCES)

        if session_id is None and explicit_required and not target_hash and session_count > 0:
            raise InstanceSelectionRequiredError()

        if session_id is None:
            logger.warning(
                "No Unity plugin reconnected within %.2fs (instance=%s)",
                max_wait_s,
                unity_instance or "default",
            )
            # At this point we've given the plugin ample time to reconnect; surface
            # a clear error so the client can prompt the user to open Unity.
            raise NoUnitySessionError(
                "No Unity plugins are currently connected")

        return session_id

    @classmethod
    async def send_command_for_instance(
        cls,
        unity_instance: str | None,
        command_type: str,
        params: dict[str, Any],
        user_id: str | None = None,
        retry_on_reload: bool = True,
    ) -> dict[str, Any]:
        """Send a command to a Unity instance.

        Args:
            unity_instance: Target instance (Name@hash or hash)
            command_type: Command type to execute
            params: Command parameters
            user_id: User ID for session isolation in remote-hosted mode
            retry_on_reload: If False, do not wait for session reconnect on reload.
        """
        try:
            session_id = await cls._resolve_session_id(
                unity_instance,
                user_id=user_id,
                retry_on_reload=retry_on_reload,
            )
        except NoUnitySessionError:
            logger.debug(
                "Unity session unavailable; returning retry: command=%s instance=%s",
                command_type,
                unity_instance or "default",
            )
            return cls._unavailable_retry_response("no_unity_session")

        if not await cls._ensure_live_connection(session_id):
            if not retry_on_reload:
                return cls._unavailable_retry_response("stale_connection")
            try:
                session_id = await cls._resolve_session_id(
                    unity_instance,
                    user_id=user_id,
                    retry_on_reload=True,
                )
            except NoUnitySessionError:
                return cls._unavailable_retry_response("no_unity_session")
            if not await cls._ensure_live_connection(session_id):
                return cls._unavailable_retry_response("stale_connection")

        # During domain reload / immediate reconnect windows, the plugin may be connected but not yet
        # ready to process execute commands on the Unity main thread (which can be further delayed when
        # the Unity Editor is unfocused). For fast-path commands, we do a bounded readiness probe using
        # a main-thread ping command (handled by TransportCommandDispatcher) rather than waiting on
        # register_tools (which can be delayed by EditorApplication.delayCall).
        # During a snippet, send the actual read with its short deadline.
        if (
            retry_on_reload
            and command_type in cls._FAST_FAIL_COMMANDS
            and command_type != "ping"
            and not cls._unanswered_snippets(session_id)
        ):
            # Play-stop / reimport sonrası domain reload 6 sn'yi rahat aşabiliyor;
            # 12 sn istemci tool-timeout'larının (Cursor ~30s) hâlâ güvenli altında.
            try:
                max_wait_s = float(os.environ.get(
                    "UNITY_MCP_SESSION_READY_WAIT_SECONDS", "12"))
            except ValueError as e:
                raw_val = os.environ.get(
                    "UNITY_MCP_SESSION_READY_WAIT_SECONDS", "12")
                logger.warning(
                    "Invalid UNITY_MCP_SESSION_READY_WAIT_SECONDS=%r, using default 12.0: %s",
                    raw_val, e)
                max_wait_s = 12.0
            max_wait_s = max(0.0, min(max_wait_s, 20.0))
            if max_wait_s > 0:
                deadline = time.monotonic() + max_wait_s
                while time.monotonic() < deadline:
                    try:
                        probe = await cls.send_command(session_id, "ping", {})
                    except Exception:
                        probe = None

                    data = probe.get("data") if isinstance(probe, dict) else None
                    if isinstance(data, dict) and data.get("reason") == "stale_connection":
                        return probe
                    if cls._unanswered_snippets(session_id):
                        break

                    # The Unity-side dispatcher responds with {status:"success", result:{message:"pong"}}
                    if isinstance(probe, dict) and probe.get("status") == "success":
                        result = probe.get("result") if isinstance(
                            probe.get("result"), dict) else {}
                        if result.get("message") == "pong":
                            break
                    await asyncio.sleep(0.1)
                else:
                    # Not ready within the bounded window: return retry hint without sending.
                    return MCPResponse(
                        success=False,
                        error=f"Unity session not ready for '{command_type}' (ping not answered); please retry",
                        hint="retry",
                    ).model_dump()

        return await cls.send_command(session_id, command_type, params)

    # ------------------------------------------------------------------
    # Blocking helpers for synchronous tool code
    # ------------------------------------------------------------------
    @classmethod
    def _run_coroutine_sync(cls, coro: "asyncio.Future[Any]") -> Any:
        if cls._loop is None:
            raise RuntimeError("PluginHub event loop not configured")
        loop = cls._loop
        if loop.is_running():
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            else:
                if running_loop is loop:
                    raise RuntimeError(
                        "Cannot wait synchronously for PluginHub coroutine from within the event loop"
                    )
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result()

    @classmethod
    def send_command_blocking(
        cls,
        unity_instance: str | None,
        command_type: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        return cls._run_coroutine_sync(
            cls.send_command_for_instance(unity_instance, command_type, params)
        )

    @classmethod
    def list_sessions_sync(cls) -> SessionList:
        return cls._run_coroutine_sync(cls.get_sessions())


def send_command_to_plugin(
    *,
    unity_instance: str | None,
    command_type: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    return PluginHub.send_command_blocking(unity_instance, command_type, params)
