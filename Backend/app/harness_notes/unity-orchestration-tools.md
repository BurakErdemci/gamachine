---
title: What do batch_execute, execute_code, execute_menu_item, execute_custom_tool and unity_dialog do?
keywords: toplu, c# çalıştır, menü, diyalog, özel araç, batch, execute code, menu item, custom tool, dialog, timeout, replay
covers: batch_execute, execute_code, execute_menu_item, execute_custom_tool, unity_dialog
---
- batch_execute takes an ordered commands array with tool and params per entry. The default limit is 25. Use "$[0].data.instanceID" in a later target to refer to an object created by the first command. Read each result before repeating a partial batch.
- execute_code runs a C# method body in Unity. Use UnityEngine.Object in full. Keep the safety checks on. In Safe Auto, execute, replay, and clear_history require approval. get_history is a read. Auto skips the approval card.
- Use refresh=true to require a clean compile before execute or replay. Use views for multiple pictures after success. The call has a 235-second reply budget, including setup and any compile. If the reply is unknown, inspect the result or history before sending the code again.
- execute_menu_item runs a menu item by path. Use manage_build for builds. A blocking menu item can time out and disconnect Unity.
- execute_custom_tool runs a project-registered Editor tool.
- unity_dialog lists or presses native Unity dialogs on the local machine. Check the dialog first. Save only changes you own. Cancel when unsure. Ask before discarding user work.

Sources: unity-mcp/Server/src/services/tools/batch_execute.py, unity-mcp/Server/src/services/tools/execute_code.py, unity-mcp/Server/src/transport/plugin_hub.py, unity-mcp/Server/src/services/tools/execute_menu_item.py, unity-mcp/Server/src/services/tools/unity_dialog.py, Backend/app/agent_guide.py.
