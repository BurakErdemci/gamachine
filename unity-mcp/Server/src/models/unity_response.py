"""Utilities for normalizing Unity transport responses."""
from __future__ import annotations

from typing import Any, Type

from models.models import MCPResponse

# Fields McpActionJournal (C#) adds to a mutating command's result: the Undo group of the
# action and prefab-link warnings. Tool wrappers must not drop them.
ACTION_META_KEYS = ("undo", "warnings")


def add_unity_failure_messages(response: Any, command: str | None = None) -> Any:
    """Apply the response model's message rule without unwrapping the transport envelope."""
    if not isinstance(response, dict):
        return response
    name = response.get("tool")
    if isinstance(name, str) and name.strip():
        command = name
    inner = response.get("result")
    if isinstance(inner, dict):
        normalized = add_unity_failure_messages(inner, command)
        if normalized is not inner:
            response = {**response, "result": normalized}
    data = response.get("data")
    rows = data.get("results") if isinstance(data, dict) else None
    if command == "batch_execute" and isinstance(rows, list):
        normalized_rows = [add_unity_failure_messages(row, command) for row in rows]
        if any(old is not new for old, new in zip(rows, normalized_rows)):
            response = {**response, "data": {**data, "results": normalized_rows}}
    return MCPResponse.with_failure_message(response, command)


def normalize_unity_response(response: Any, command: str | None = None) -> Any:
    """Normalize Unity's {status,result} payloads into MCPResponse shape."""
    if not isinstance(response, dict):
        return response

    status = response.get("status")
    result = response.get("result") if isinstance(
        response.get("result"), dict) else response.get("result")

    # Already MCPResponse-shaped
    if "success" in response:
        return add_unity_failure_messages(response, command)
    if isinstance(result, dict) and "success" in result:
        return add_unity_failure_messages(result, command)

    if status is None:
        return response

    payload = result if isinstance(result, dict) else {}
    action_meta = {k: payload[k] for k in ACTION_META_KEYS if k in payload}
    if action_meta:
        payload = {k: v for k, v in payload.items() if k not in action_meta}
    success = status == "success"
    message = payload.get("message")
    if not isinstance(message, str) or not message.strip():
        message = response.get("message")
    error = payload.get("error")
    if not isinstance(error, str) or not error.strip():
        error = response.get("error")

    data = payload.get("data")
    if data is None and isinstance(payload, dict) and payload:
        data = {k: v for k, v in payload.items() if k not in {
            "message", "error", "status", "code"}}
        if not data:
            data = None

    normalized: dict[str, Any] = {
        "success": success,
        "message": message,
        "error": error if not success else None,
        "data": data,
    }

    if not success:
        context = {**normalized, "status": status}
        for key in ("code", "state", "command"):
            if key in payload or key in response:
                context[key] = payload.get(key) or response.get(key)
        normalized["message"] = MCPResponse.with_failure_message(context, command)["message"]
        if not normalized["error"]:
            normalized["error"] = normalized["message"]

    normalized.update(action_meta)
    return add_unity_failure_messages(normalized, command)


def parse_resource_response(response: Any, typed_cls: Type[MCPResponse]) -> MCPResponse:
    """Parse a Unity response into a typed response class.

    Returns a base ``MCPResponse`` for error responses so that typed subclasses
    with strict ``data`` fields (e.g. ``list[str]``) don't raise Pydantic
    validation errors when ``data`` is ``None``.
    """
    if not isinstance(response, dict):
        return response

    # Detect errors from both normalized (success=False) and raw (status="error") shapes.
    if response.get("success") is False or response.get("status") == "error":
        response = add_unity_failure_messages(response)
        return MCPResponse(
            success=False,
            error=response.get("error"),
            message=response.get("message"),
        )

    return typed_cls(**response)
