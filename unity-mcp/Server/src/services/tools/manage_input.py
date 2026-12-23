"""Çalışan oyuna sanal cihazlar üzerinden girdi gönderir.

Bu araç, unity-mcp'de eksik olan tek halkayı kapatıyor: play mode'a girmek
(manage_editor) ve ne olduğunu görmek (manage_camera screenshot, read_console)
zaten vardı, ama oyuna MÜDAHALE etmenin yolu yoktu.

Mekanik: Unity'nin eski `UnityEngine.Input` API'si salt okunurdur, dışarıdan
beslenemez. Input System'in `QueueStateEvent`'i olayı Unity sürecinin içinden
üretir — pencere odağı gerekmez, kullanıcı bu sırada makinesini kullanabilir.
⚠️ Sınır: oyun kodu hâlâ `Input.GetKey` yazıyorsa bu olayları GÖRMEZ.
⚠️ `action="describe"` bunu ÖLÇMEZ — 2. doğrulama turunda düzeltildi (4 Ağu 2026);
bu satır önce "tam olarak bunu ölçüyor" diyordu ve aynı dosyanın araç açıklaması
doğruyu söylerken docstring yanlışta kalmıştı. describe yalnız proje genelindeki
Active Input Handling ayarını okuyor; "Both" ayarlı iki projeden girdisi çalışan
ile çalışmayan AYNI cevabı verir. Yine de arıza aramaya başlanacak ilk yer orası.
"""

from typing import Annotated, Any

from fastmcp import Context
from mcp.types import ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
from transport.unity_transport import send_with_unity_instance
from transport.legacy.unity_connection import async_send_command_with_retry

# C# tarafındaki ManageInput.MaxSequenceSeconds ile AYNI olmak zorunda; ikisi
# ayrışırsa test_manage_input.py'deki nöbetçi kırmızıya döner.
MAX_SEQUENCE_SECONDS = 20.0

# Diziye tanınan taşıma penceresi: tavan + kare payı.
SEQUENCE_TIMEOUT_SECONDS = 40.0

INSPECTION_ACTIONS = ["describe"]
KEYBOARD_ACTIONS = ["key"]
POINTER_ACTIONS = ["mouse_move", "mouse_button", "scroll"]
GAMEPAD_ACTIONS = ["gamepad"]
UI_ACTIONS = ["ui_click"]
COMPOSITE_ACTIONS = ["sequence"]
LIFECYCLE_ACTIONS = ["reset"]

ALL_ACTIONS = (
    INSPECTION_ACTIONS
    + KEYBOARD_ACTIONS
    + POINTER_ACTIONS
    + GAMEPAD_ACTIONS
    + UI_ACTIONS
    + COMPOSITE_ACTIONS
    + LIFECYCLE_ACTIONS
)


@mcp_for_unity_tool(
    group="core",
    description=(
        "Send simulated Unity player input in unpaused Play mode.\n"
        "Virtual input reaches Input System code only. describe works outside Play mode and "
        "reports bridge/device state, held keys/buttons, cached sticks/triggers, project-wide "
        "Active Input Handling and playMode.frameCount. Both can still mean legacy gameplay "
        "input. Compare frameCount across calls to detect a stall.\n"
        "ui_click needs only uGUI. It runs all onClick listeners directly, bypassing EventSystem "
        "raycasts and parent CanvasGroup checks. reset clears held controls and removes virtual "
        "devices."
    ),
    annotations=ToolAnnotations(
        title="Manage Input",
        destructiveHint=True,
    ),
)
async def manage_input(
    ctx: Context,
    action: Annotated[str, "One of: " + ", ".join(ALL_ACTIONS)],
    target: Annotated[
        str | None,
        "ui_click: active uGUI Button name or hierarchy path. Sequence ui_click sets target on "
        "the step.",
    ] = None,
    properties: Annotated[
        dict[str, Any] | str | None,
        "key: key or keys[]. mouse_button: button or buttons[] (Left, Right, Middle, Forward, "
        "Back). Both use state down/up/tap. Default tap presses and releases after duration_ms "
        "(50).\n"
        "mouse_move: {x,y} absolute or {dx,dy} relative. scroll: x horizontal, y or amount "
        "vertical.\n"
        "gamepad: left_stick/right_stick {x,y}, left_trigger/right_trigger, "
        "buttons_down/buttons_up arrays. Omitted controls keep their state.\n"
        "sequence: steps[] objects with type and action fields at the same level. Types: wait "
        "({ms}), key, mouse_move, mouse_button, scroll, gamepad, ui_click. Max 200 steps and 20 "
        "s. Default taps count 50 ms and negative durations are rejected. Step failure stops "
        "execution and reports stillHeld.",
    ] = None,
) -> dict[str, Any]:
    """Send simulated player input into a running Unity play mode session."""
    action_normalized = (action or "").lower()

    if action_normalized not in ALL_ACTIONS:
        return {
            "success": False,
            "message": (
                f"Unknown action '{action}'. Available actions — "
                f"inspection: {', '.join(INSPECTION_ACTIONS)}; "
                f"keyboard: {', '.join(KEYBOARD_ACTIONS)}; "
                f"pointer: {', '.join(POINTER_ACTIONS)}; "
                f"gamepad: {', '.join(GAMEPAD_ACTIONS)}; "
                f"ui: {', '.join(UI_ACTIONS)}; "
                f"composite: {', '.join(COMPOSITE_ACTIONS)}; "
                f"lifecycle: {', '.join(LIFECYCLE_ACTIONS)}."
            ),
        }

    unity_instance = await get_unity_instance_from_context(ctx)

    params_dict: dict[str, Any] = {"action": action_normalized}
    if properties is not None:
        params_dict["properties"] = properties
    if target is not None:
        params_dict["target"] = target

    if action_normalized == "sequence":
        # Denetimde ölçüldü (4 Ağu 2026): taşımanın varsayılan yanıt penceresi
        # 30 saniye (plugin_hub.COMMAND_TIMEOUT) ve HİÇBİR araç bunu uzatmıyordu.
        # Sonuç, zaman aşımından SONRA hâlâ girdi gönderen yetim bir C# işiydi:
        # kullanıcı hatayı görüp yeni komut verdiğinde eski dizi onun üstüne
        # yazıyordu. C# tavanı (20s) zaten pencerenin altında; bu satır taşımaya
        # ayrıca pay bırakıyor, böylece ağır bir karede sınıra sürtmüyoruz.
        params_dict["timeout_seconds"] = SEQUENCE_TIMEOUT_SECONDS

    result = await send_with_unity_instance(
        async_send_command_with_retry,
        unity_instance,
        "manage_input",
        params_dict,
    )

    if not isinstance(result, dict):
        return {"success": False, "message": str(result)}
    return result
