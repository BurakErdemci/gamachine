---
title: How can I see the Unity Editor with capture_unity_screenshot or unity_window_capture?
keywords: ekran görüntüsü, unity penceresi, görsel kontrol, screenshot, capture, editor window, dialog, görüntü
covers: capture_unity_screenshot, unity_window_capture
---
Both editor tools default to a 768 px preview. For more detail use capture_unity_screenshot(full=true) or unity_window_capture(max_size=1280) (up to 1920).

- capture_unity_screenshot() (API loop) captures the Unity Editor window. On macOS it captures the Unity window when it can find it and the full screen otherwise. On Windows it can capture a minimized or background window. On Linux it takes the whole screen. It needs Pillow. Use it only when a visual check is needed. Allowed in read-only runs.
- unity_window_capture (Unity MCP): Windows only. Captures the whole editor window (Console, Inspector, Game view) and the project's open dialogs from outside Unity, so it still works while Unity is blocked by a dialog. It is only there while the Unity connection is up (see unity-connection-states).
- play_capture waits for shaders. Pictures of a game camera include the game UI; free and random views do not. Set resolution=[width,height] (capture_resolution in execute_code) for the PNG at path. max_size only caps the play_capture preview.

Sources: Backend/app/tools/screenshot_tool.py, unity-mcp/manifest.json, Backend/app/agent_guide.py, Backend/app/agentic/agent_runner.py.
