---
title: How do API providers and CLI providers differ in tools and tool names?
keywords: sağlayıcı, model, api, cli, abonelik, ollama, araç adı, provider, claude code, codex, gemini, openai, tool names, save_file, write_file, gm_browser, gm_computer, mcp, sign in
covers:
---
Each chat chooses a subscription CLI, cloud API provider, or local Ollama model.

- API tools use names such as read_file, write_file, search_in_project, run_command, harness_search, and send_chat_message. The API runner loads the selected provider's SDK on first use.
- CLIs with unityai use read_file, list_directory, save_file, delete_file and bash (also run_terminal_command and execute_shell_command). They also get the chat mail and harness tools there. Claude uses its own file and command tools and gets chat mail and harness tools through gamachine. Read-only Claude gets gamachineHarness.
- Unity MCP tools use their own names in the API loop and the unityMCP namespace on CLI. Availability depends on the chat and connection.
- In the API loop, desktop, browser and connector names have gm_computer__, gm_browser__ and gm_connectors__ prefixes. CLI server names vary by provider.
- Ollama uses the plain response path without Gamachine function tools.
- CLI sign-in can be started from Settings for supported CLIs. Availability depends on local installation and account readiness.

Sources: docs/providers.md, Backend/app/agentic/stdio_toolset.py, Backend/app/unity_ai_mcp/server.py, Backend/app/unity_ai_mcp/harness_server.py, Backend/app/agentic/agent_runner.py, Backend/app/lazy_sdk.py, Backend/app/routes/config_routes.py.
