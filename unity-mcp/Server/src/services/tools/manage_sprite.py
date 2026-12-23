"""
2D sprite animation tool.
Automates: sprite sheet slicing, AnimationClip creation from sliced frames,
and AnimatorController generation.
"""
import json
from typing import Annotated, Any, Literal, get_args

from fastmcp import Context
from fastmcp.tools import ToolResult
from mcp.types import ImageContent, TextContent, ToolAnnotations

from services.registry import mcp_for_unity_tool
from services.tools import get_unity_instance_from_context
from transport.unity_transport import send_with_unity_instance
from transport.legacy.unity_connection import async_send_command_with_retry

SpriteAction = Literal[
    "get_info", "slice_sheet", "setup_clips", "setup_controller", "full_setup", "add_keyframe_anim",
]

VALID_ACTIONS: list[str] = list(get_args(SpriteAction))


def _sprite_image_result(result: dict[str, Any], image_base64: str) -> ToolResult:
    mime = "image/png"
    payload = image_base64
    if image_base64.startswith("data:") and ";base64," in image_base64:
        prefix, payload = image_base64.split(";base64,", 1)
        mime = prefix[5:] or "image/png"

    meta = result.copy()
    meta.pop("image_base64")
    return ToolResult(content=[
        TextContent(type="text", text=json.dumps(meta)),
        ImageContent(type="image", data=payload, mimeType=mime),
    ])


@mcp_for_unity_tool(
    group="animation",
    description=(
        "Slice sprite sheets, build clips and controllers, or keyframe GameObjects without a "
        "sheet.\n"
        "get_info returns import settings, paged slices and a first-page PNG/JPEG preview when "
        "available.\n"
        "full_setup runs slice, clips, then controller."
    ),
    annotations=ToolAnnotations(
        title="Manage Sprite",
        destructiveHint=True,
    ),
)
async def manage_sprite(
    ctx: Context,
    action: Annotated[SpriteAction, ""],
    path: Annotated[str | None, "Sprite texture asset under Assets/."] = None,
    cols: Annotated[
        int | None,
        "slice_sheet/full_setup grid columns. Slicing replaces existing slices.",
    ] = None,
    rows: Annotated[int | None, "Default 1 or derived from frame_height."] = None,
    frame_width: Annotated[int | None, "Pixels, alternative to cols."] = None,
    frame_height: Annotated[int | None, "Pixels, alternative to rows."] = None,
    base_name: Annotated[str | None, "Frame prefix, default texture filename."] = None,
    filter_mode: Annotated[
        Literal["point", "bilinear", "trilinear"] | None,
        "Reapplied on every slice, default point. get_info reports Point, Bilinear or Trilinear.",
    ] = None,
    clips: Annotated[
        list[dict[str, Any]] | None,
        "{name,start_frame=0,end_frame=last,fps=12,loop=name-based}. setup_controller uses "
        "{name,path} with .anim paths. Idle is default, one walk/run is a plain state, 2+ use a "
        "1D Speed blend tree. Jump/attack/hurt-type names use Any State triggers. Others are "
        "plain states.",
    ] = None,
    animation_name: Annotated[
        str | None,
        "full_setup without clips: all frames at 12 fps, default sheet name. Idle/walk/run-type "
        "names loop.",
    ] = None,
    output_dir: Annotated[
        str | None,
        "Clips and full_setup controller default to the sheet folder.",
    ] = None,
    controller_path: Annotated[
        str | None,
        "Appends .controller as needed. full_setup defaults to "
        "<output_dir>/<sheet_name>_Controller.controller.",
    ] = None,
    overwrite: Annotated[
        bool,
        "Replace .anim/.controller. Otherwise skip clips (CLIP_EXISTS) and fail on an existing "
        "controller (CONTROLLER_EXISTS).",
    ] = False,
    add_to_scene: Annotated[
        bool,
        "full_setup assigns the controller, adding Animator and SpriteRenderer if absent "
        "(SCENE_SPRITE_RENDERER_ADDED for renderer).",
    ] = False,
    scene_target: Annotated[
        str | None,
        "With add_to_scene, name one GameObject (inactive counts). Missing, unmatched or "
        "ambiguous names fail at add_to_scene after asset writes.",
    ] = None,
    # The numbers below are documentation, not enforcement: SpriteParams and
    # SpriteImportSetup.GetInfo are what actually refuse an out-of-range page_size, and
    # this text is what the generated reference publishes to callers. Two copies, so
    # changing the C# bounds means changing this line in the same commit.
    page_size: Annotated[int | None, "get_info slices, 1–4096, default 512."] = None,
    cursor: Annotated[
        int | None,
        "get_info slice offset. Reuse next_cursor (null on last page).",
    ] = None,
    target: Annotated[str | None, "GameObject name or path for add_keyframe_anim."] = None,
    clip_name: Annotated[str | None, "add_keyframe_anim default NewAnimation."] = None,
    property: Annotated[
        Literal["position", "rotation", "scale", "alpha", "color"] | None,
        "Transform for position/rotation/scale, CanvasGroup (auto-added) or Image.color.a for "
        "alpha, SpriteRenderer or Image for color.",
    ] = None,
    keyframes: Annotated[
        list[dict[str, Any]] | None,
        "[{time in seconds,value,easing}]. Value: [x,y,z] for transform, float for alpha, [r,g,b] "
        "for color. Easing: linear, ease_in, ease_out, ease_in_out.",
    ] = None,
    loop: Annotated[bool | None, "Default: auto-detect from clip name."] = None,
) -> dict[str, Any] | ToolResult:
    """2D sprite animation tool."""

    action_lower = action.lower() if action else ""

    if action_lower not in VALID_ACTIONS:
        return {
            "success": False,
            "message": f"Unknown action '{action}'. Valid: {', '.join(VALID_ACTIONS)}",
        }

    # Python-side validation
    if action_lower in ("get_info", "slice_sheet", "setup_clips", "full_setup") and not path:
        return {"success": False, "message": f"'path' is required for action '{action}'."}

    if action_lower in ("slice_sheet", "full_setup") and cols is None and frame_width is None:
        return {"success": False, "message": f"'cols' or 'frame_width' is required for '{action}'. "
                "Use get_info first to view the sheet image, count the grid visually, then call full_setup with cols/rows."}

    if action_lower == "setup_controller" and not controller_path:
        return {"success": False, "message": "'controller_path' is required for setup_controller (e.g. 'Assets/Animators/Hero.controller')."}

    if action_lower == "add_keyframe_anim":
        if not target:
            return {"success": False, "message": "'target' is required for add_keyframe_anim."}
        if not property:
            return {"success": False, "message": "'property' is required for add_keyframe_anim."}
        if not keyframes:
            return {"success": False, "message": "'keyframes' is required for add_keyframe_anim."}

    unity_instance = await get_unity_instance_from_context(ctx)

    # `or None` on the two flags, so a False is dropped rather than sent: the C# side
    # reads a missing key as the default, and forwarding every argument buries the real
    # ones in nulls on the wire.
    optional = {
        "path": path, "cols": cols, "rows": rows,
        "frame_width": frame_width, "frame_height": frame_height,
        "base_name": base_name, "filter_mode": filter_mode, "clips": clips,
        "animation_name": animation_name, "output_dir": output_dir,
        "controller_path": controller_path, "page_size": page_size,
        "cursor": cursor, "scene_target": scene_target,
        "overwrite": overwrite or None, "add_to_scene": add_to_scene or None,
        "target": target, "clip_name": clip_name, "property": property,
        "keyframes": keyframes, "loop": loop,
    }

    params: dict[str, Any] = {"action": action_lower}
    params.update({k: v for k, v in optional.items() if v is not None})

    result = await send_with_unity_instance(
        async_send_command_with_retry,
        unity_instance,
        "manage_sprite",
        params,
    )
    if action_lower == "get_info" and isinstance(result, dict) and result.get("success") is True:
        image_base64 = result.get("image_base64")
        if isinstance(image_base64, str) and image_base64:
            return _sprite_image_result(result, image_base64)
    return result if isinstance(result, dict) else {"success": False, "message": str(result)}
