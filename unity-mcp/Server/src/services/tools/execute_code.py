"""
Execute arbitrary C# code inside the Unity Editor.

Supports execute, history, replay, and clear actions with basic blocked-pattern
checks. Code is compiled by Unity's own compiler (AssemblyBuilder) — same C#
language version as the project, references resolved by Unity.

WARNING: This tool runs arbitrary code in the Unity Editor process.
Safety checks block known dangerous patterns but are NOT a security sandbox.
"""
import asyncio
from time import monotonic
from typing import Annotated, Any, Literal

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
# Not from play_capture: importing a tool here would register it early and change the tool order.
from services.tools._playtest_common import MAX_SIZE, MIN_SIZE, is_int, shape_image_result, validate_views
from transport.unity_transport import send_with_unity_instance
from models.models import MCPResponse
from transport.plugin_hub import SNIPPET_CALL_BUDGET, snippet_reply_unknown, snippet_timed_out
from transport.legacy.unity_connection import async_send_command_with_retry


# Leave time inside the 240 s client budget for session resolution and the hub's reply cushion.
_EXECUTION_BUDGET_SECONDS = 210
_CALL_BUDGET_SECONDS = SNIPPET_CALL_BUDGET


@mcp_for_unity_tool(
    description=(
        "Execute arbitrary C# code inside the Unity Editor. "
        "The code runs as a method body with access to UnityEngine and UnityEditor namespaces. "
        "Use 'return' to send data back. Compiled by Unity's own compiler — "
        "same C# language version as the project, full access to project types. "
        "Actions: execute (run code), get_history (list past executions), "
        "replay (re-run a history entry), clear_history. "
        "Set capture to return a game camera image with a successful execution or replay, "
        "including blank_reason if the image is flat. "
        "Use refresh=true to compile the project before execute or replay. "
        "Use views for a numbered sheet of named, free or random views."
    ),
    # Buradan "NOTE: safety_checks ... is not a full sandbox" cümlesi KALDIRILDI.
    # Canlı testte ölçüldü (31 Tem 2026): engellenen bir desenle karşılaşan model
    # doğrudan `safety_checks: false` önerdi. Sebep hata mesajı değildi — o zaten
    # düzeltilmişti — ŞEMANIN kendisiydi. Hata mesajı yalnız engellendiğinde
    # görünür, şema HER çağrıda okunuyor; yani daha güçlü bir öğretme yüzeyi.
    # "Tam bir kum havuzu değil" uyarısı geliştirici için doğru ve değerli, ama
    # yeri modelin okuduğu metin değil, bu yorum.
    group="scripting_ext",
    annotations=ToolAnnotations(
        title="Execute Code",
        destructiveHint=True,
    ),
)
async def execute_code(
    ctx: Context,
    action: Annotated[
        Literal["execute", "get_history", "replay", "clear_history"],
        "Action to perform. Defaults to execute.",
    ] = "execute",
    code: Annotated[
        str,
        "C# code to execute (for 'execute' action). Must be a valid method body. "
        "Access UnityEngine and UnityEditor namespaces. Use 'return' to send data back.",
    ] | None = None,
    # Açıklama modele KOMUT veriyor, bilgi vermiyor. Eski hali engellenen
    # desenlerin listesini ve "advanced bypass is possible" cümlesini taşıyordu;
    # yani modele hem neyin engellendiğini hem de nasıl aşılacağını söylüyordu.
    # Bir savunmanın parametre açıklaması, o savunmanın kullanım kılavuzu olamaz.
    safety_checks: Annotated[
        bool,
        "Leave at the default. Turning this off is the human operator's decision, "
        "not a way around a blocked pattern: if a pattern is blocked, rewrite the "
        "code without it or ask the user.",
    ] = True,
    index: Annotated[
        int,
        "History entry index to replay (for 'replay' action).",
    ] | None = None,
    limit: Annotated[
        int,
        "Number of history entries to return (for 'get_history' action, 1-50). Default: 10.",
    ] = 10,
    capture: Annotated[bool, "Return an inline game camera image after success."] = False,
    capture_camera: Annotated[str | None, "Camera name for the image, default main camera."] = None,
    capture_max_size: Annotated[int | None, "Longest side in px, 16..1280; defaults to 640 or 1280 with views."] = None,
    refresh: Annotated[bool, "Compile the project and require a clean verdict before execute or replay."] = False,
    views: Annotated[list[str | dict[str, Any]] | None, "Same views as play_capture. Implies capture."] = None,
) -> dict[str, Any] | ToolResult:
    started = monotonic()
    unity_instance = await get_unity_instance_from_context(ctx)

    params_dict: dict[str, Any] = {"action": action}

    if action == "execute":
        if code is None:
            return {"success": False, "message": "Parameter 'code' is required for 'execute' action."}
        params_dict["code"] = code
        params_dict["safety_checks"] = safety_checks
    elif action == "replay":
        if index is None:
            return {"success": False, "message": "Parameter 'index' is required for 'replay' action."}
        params_dict["index"] = index
        # `safety_checks` replay'de de AÇIKÇA gönderiliyor. Eskiden gönderilmiyordu
        # ve C# tarafı geçmişteki değeri miras alıyordu (`ExecuteCode.cs`
        # `HandleReplay` → `entry.safetyChecksEnabled`): bir kez `false` ile
        # koşan kod, sonraki her replay'de sessizce yine kontrolsüz koşuyordu.
        # Onay kartı da bunu gösteremiyordu, çünkü kart yalnız gönderilen
        # parametreleri yazıyor — kullanıcı `action: replay, index: 3` görüp
        # güvenlik kontrollerinin kapalı olduğunu BİLEMİYORDU.
        params_dict["safety_checks"] = safety_checks
    elif action == "get_history":
        params_dict["limit"] = max(1, min(limit, 50))

    if not isinstance(capture, bool):
        return {"success": False, "message": "capture must be a boolean."}
    if not isinstance(refresh, bool):
        return {"success": False, "message": "refresh must be a boolean."}
    runs_code = action in ("execute", "replay")
    if refresh and not runs_code:
        return {"success": False, "message": "refresh is only available for execute and replay."}

    want_views = views is not None and runs_code
    if want_views:
        if capture_camera is not None:
            return {"success": False, "message": "Use either capture_camera or views."}
        issue = validate_views(views)
        if issue:
            return {"success": False, "message": issue}
        params_dict["views"] = views

    want_capture = (capture or want_views) and runs_code
    if want_capture:
        if capture_max_size is None:
            capture_max_size = MAX_SIZE if want_views else 640
        if not is_int(capture_max_size) or not MIN_SIZE <= capture_max_size <= MAX_SIZE:
            return {
                "success": False,
                "message": f"capture_max_size must be an integer in {MIN_SIZE}..{MAX_SIZE}, got {capture_max_size!r}.",
            }
        if capture_camera is not None:
            if not isinstance(capture_camera, str) or not capture_camera.strip():
                return {"success": False, "message": "capture_camera must be a non-empty camera name."}
            params_dict["capture_camera"] = capture_camera.strip()
        # A package that predates views would treat capture=true as a single-camera request.
        if not want_views:
            params_dict["capture"] = True
        params_dict["capture_max_size"] = capture_max_size

    if refresh:
        # Discovery registers tools in order; load this dependency only when called.
        from services.tools.refresh_unity import refresh_unity

        refreshed = await refresh_unity(ctx, compile="request", wait_for_ready=True)
        if hasattr(refreshed, "model_dump"):
            refreshed = refreshed.model_dump()
        data = refreshed.get("data")
        verdict = data.get("compile") if isinstance(data, dict) else None
        if not isinstance(verdict, dict):
            verdict = {"verdict": "unknown"}
        if not refreshed.get("success") or verdict.get("verdict") != "clean":
            status = verdict.get("verdict", "unknown")
            reason = verdict.get("note") or refreshed.get("message") or refreshed.get("error")
            message = f"Code did not run. Project compile verdict: {status}."
            if reason:
                message += f" {reason}"
            return {"success": False, "message": message, "data": {"compile": verdict}}

    if runs_code:
        remaining = _EXECUTION_BUDGET_SECONDS - int(monotonic() - started)
        # The hub's default timeout is 30 seconds, even for a smaller requested value.
        if remaining < 30:
            return {"success": False, "message": "Code did not run. Too little time remains in the execution budget."}
        params_dict["timeout_seconds"] = remaining

    params_dict = {k: v for k, v in params_dict.items() if v is not None}

    request = send_with_unity_instance(
        async_send_command_with_retry,
        unity_instance,
        "execute_code",
        params_dict,
    )
    try:
        if runs_code:
            response = await asyncio.wait_for(request, timeout=_CALL_BUDGET_SECONDS - (monotonic() - started))
        else:
            response = await request
    except (asyncio.TimeoutError, TimeoutError):
        if not runs_code:
            raise
        message = snippet_reply_unknown("Timed out waiting for Unity.")["message"]
        if refresh:
            message = f"Project compile clean. {message}"
        return {"success": False, "message": message, "data": None}

    if isinstance(response, MCPResponse):
        response = response.model_dump()
    if not isinstance(response, dict):
        return {"success": False, "message": str(response) or "Unity command failed."}

    message = response.get("message") or response.get("error") or ""
    if not response.get("success") and not message:
        message = "Unity command failed."
    if runs_code and not response.get("success"):
        detail = response.get("error") or message or ""
        data = response.get("data")
        reason = data.get("reason") if isinstance(data, dict) else None
        if reason == "execute_code_reply_unknown" or snippet_timed_out("execute_code", detail):
            message = snippet_reply_unknown(detail)["message"]

    result = {
        "success": response.get("success", False),
        "message": message,
        "data": response.get("data"),
    }
    if refresh:
        result["message"] = f"Project compile clean. {result['message']}".rstrip()
    if want_capture and result["success"]:
        captured = response.get("capture")
        if want_views and not (isinstance(captured, dict) and isinstance(captured.get("views"), list)):
            if not response.get("capture_error") or captured is not None:
                result["capture_error"] = "This Unity package did not return views. Update the MCP for Unity package."
                return result
        if "capture_error" in response:
            result["capture_error"] = response["capture_error"]
        if "capture" in response:
            result["capture"] = response["capture"]
        return shape_image_result(result, data_key="capture")
    return result
