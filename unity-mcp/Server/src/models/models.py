from typing import Any
from datetime import datetime
from pydantic import BaseModel, Field, model_validator


class MCPResponse(BaseModel):
    success: bool
    message: str | None = None
    error: str | None = None
    data: Any | None = None
    # Optional hint for clients about how to handle the response.
    # Supported values:
    #   - "retry": Unity is temporarily reloading; call should be retried politely.
    hint: str | None = None

    @staticmethod
    def with_failure_message(response: dict[str, Any], command: str | None = None) -> dict[str, Any]:
        """Supply human-readable text while retaining the original error and data."""
        if not (
            response.get("success") is False or response.get("status") == "error"
            or response.get("_mcp_status") == "error" or response.get("callSucceeded") is False
        ):
            return response

        def text(value: Any) -> str | None:
            return value if isinstance(value, str) and value.strip() else None

        if text(response.get("message")):
            return response
        data = response.get("data")
        state = text(data.get("state")) if isinstance(data, dict) else None
        detail = text(response.get("code")) or text(response.get("state")) or state or text(response.get("status"))
        name = text(response.get("tool")) or text(response.get("command")) or command or "Unity command"
        inner = response.get("result")
        inner_message = text(inner.get("message")) if isinstance(inner, dict) else None
        suffix = f" ({detail})" if detail else ""
        message = text(response.get("error")) or inner_message or f"{name} failed without a reason{suffix}."
        return {**response, "message": message}

    @model_validator(mode="before")
    @classmethod
    def _ensure_failure_message(cls, response: Any) -> Any:
        return cls.with_failure_message(response) if isinstance(response, dict) else response


class ToolParameterModel(BaseModel):
    name: str
    description: str | None = None
    type: str = Field(default="string")
    required: bool = Field(default=True)
    default_value: str | None = None


class ToolDefinitionModel(BaseModel):
    name: str
    description: str | None = None
    structured_output: bool | None = True
    requires_polling: bool | None = False
    poll_action: str | None = "status"
    max_poll_seconds: int = 0
    parameters: list[ToolParameterModel] = Field(default_factory=list)


class UnityInstanceInfo(BaseModel):
    """Information about a Unity Editor instance"""
    id: str  # "ProjectName@hash" or fallback to hash
    name: str  # Project name extracted from path
    path: str  # Full project path (Assets folder)
    hash: str  # 8-char hash of project path
    port: int  # TCP port
    status: str  # "running", "reloading", "offline"
    last_heartbeat: datetime | None = None
    unity_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for JSON serialization"""
        return {
            "id": self.id,
            "name": self.name,
            "path": self.path,
            "hash": self.hash,
            "port": self.port,
            "status": self.status,
            "last_heartbeat": self.last_heartbeat.isoformat() if self.last_heartbeat else None,
            "unity_version": self.unity_version
        }
