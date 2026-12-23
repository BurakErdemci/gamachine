---
title: Is Unity connected, what do its states mean for my tools, and how do I reopen a crashed editor?
keywords: unity bağlı mı, bağlantı, kapalı, yanıt vermiyor, toggle, port, unity mcp, connected, off, not responding, blocked, editor closed, çöktü, kapandı, yeniden aç, crash, crashed, reopen, restart unity
covers: 
---
The Unity tools depend on a Unity MCP switch in the app and on the Editor being reachable.

- Status values from the manager: off (server stopped), starting, running (server up, Editor not connected yet), connected (server up and Unity connected), blocked (another program holds the MCP port, which needs a user action).
- Switch off: you get no Unity tools. The system prompt says so; work with files only and ask the user to turn the switch on if the task needs the editor.
- Switch on but the Editor does not answer (closed, compiling or showing a modal dialog): the prompt says to ask the user to open or unfreeze Unity, or continue file-only and say what is unchecked.
- Connected: the Unity MCP tools are offered. API providers see them only while the tool cache is current; CLI providers see them as mcp__unityMCP__<name>.
- The user turns the switch on in the app with Unity already open; if the Editor is closed it cannot connect.
- Call harness_status and read unity_mcp to see the current value.

If the editor crashed while you were working:

- Make sure it is gone: no Unity process has this project in its -projectPath. An editor that is only busy or shows a dialog still has one. A project opens in one editor; never start a second.
- Reopen only an editor that was open in this chat and crashed. If the user closed it, ask.
- Start the version named in ProjectSettings/ProjectVersion.txt from the terminal. Windows: Start-Process "C:\Program Files\Unity\Hub\Editor\<version>\Editor\Unity.exe" -ArgumentList '-projectPath "<project>"'. macOS: open -na "/Applications/Unity/Hub/Editor/<version>/Unity.app" --args -projectPath "<project>".
- Wait until harness_status says connected, then open your scene. Unsaved scene changes are lost: check what is there before you build on it.
- The reason stands at the end of Editor-prev.log (%LOCALAPPDATA%\Unity\Editor, ~/Library/Logs/Unity). A common one is hundreds of rendered frames in one call: render a few per call.

Sources: Backend/app/unity_ai_mcp/unity_mcp_manager.py (UnityMCPStatus), Backend/app/agent_guide.py, Backend/app/tools/unity_mcp_tools.py, Backend/app/unity_tool_policy.py, docs/unity-mcp.md.
