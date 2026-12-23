---
title: How do write_file, save_file and delete_file work and when do they ask for approval?
keywords: yaz, sil, silme, silebilir, dosya, kaydet, onay, write, save, delete, remove, create, edit, diff, approval card
covers: write_file, save_file, delete_file
---
write_file and delete_file are the API-loop tools; save_file and delete_file are the same actions on CLI providers.

- write_file(file_path, content): writes the whole file and creates missing folders. API / Ollama writes, including outside paths, need no card in auto. In balanced mode write_file asks for a card when the path is protected: a path outside the workspace, the workspace root, any top-level entry starting with a dot, anything under .git, .claude, .cursor, .opencode, .agents, .gemini, .codex, .vscode or ProjectSettings, a file named .mcp.json or opencode.json, manifest.json or packages-lock.json directly inside a Packages folder, or a Windows 8.3 short name (like PROJEC~1) anywhere in the path.
- save_file(path, content): the CLI write route through the approval bridge. Outside paths get a diff card in balanced and no card in auto.
- delete_file: asks for approval (a delete card) on the API loop and on CLI providers, subject to the approval mode (see approval-modes).
- Fixed rule in every mode and for every provider: inside a Unity project you cannot write, delete, move or rename a .meta file, and cannot write Unity YAML assets (scene, prefab, material, controller, anim ...) as raw text. Use the Unity tools instead (see unity-file-rule).
- delete_file refuses outside paths on both routes.
- Read-only runs refuse writes and deletes with "Yan sohbet salt okunur; bu araç reddedildi."

Sources: Backend/app/tools/file_tools.py, Backend/app/unity_ai_mcp/tools/file_tools.py, Backend/app/agentic/agent_runner.py (_approval_prompt, _balanced_approval_prompt), Backend/app/action_risk.py (_classify_write, protected_reason), docs/security.md.
