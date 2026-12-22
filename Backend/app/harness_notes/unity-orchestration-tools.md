---
title: What do batch_execute, execute_code, execute_menu_item, execute_custom_tool and unity_dialog do?
keywords: toplu, c# çalıştır, menü, diyalog, özel araç, batch, execute code, menu item, custom tool, dialog, press
covers: batch_execute, execute_code, execute_menu_item, execute_custom_tool, unity_dialog
---
These Unity MCP tools run several steps, arbitrary code or menu items, or answer editor dialogs.

- batch_execute groups independent edits, such as setting 10 properties. Send one commands array of {tool, params} entries (default limit 25). To configure a newly created object, set the next command's target to "$[0].data.instanceID". Check each result before retrying a partial batch.
- execute_code (scripting_ext group): runs a C# snippet in the Editor with implicit usings (write UnityEngine.Object in full). When the approval mode is not auto every call opens an approval card; in auto mode none. It can run your editor programs. Use refresh=true to compile before running and views to return a sheet of pictures after success.
- execute_menu_item: runs an Editor menu item. Not for builds: a menu item that builds the player blocks the editor, times out after ~30 s and drops the Unity connection; build with manage_build (action=build, then status/wait).
- Neither execute_code nor execute_menu_item can be checked against the fixed Unity file rule, because what they touch is not visible in their arguments.
- execute_custom_tool runs custom Editor tools registered by the project.
- unity_dialog: list or press buttons of native Unity dialogs. While a dialog is open nothing runs. Read it with list, answer with press: Save when the changes are yours, Cancel when unsure, never Don't Save or Discard unless the user asked. Pressing can save or discard user work.

Sources: docs/unity-mcp.md, docs/security.md, Backend/app/agent_guide.py, unity-mcp/manifest.json.
