---
title: What are harness_search, harness_read and harness_status and how do I use them?
keywords: araç, özellik, sınır, not, arama, durum, yardım, harness, tools, features, limits, notes, search, status, help
covers: harness_search, harness_read, harness_status
---
- harness_search(query) finds notes by Turkish or English words and tool names. Read the returned id, title, and summary.
- harness_read(note_id) returns the note's full text. An unknown id returns an error. The API reply also includes known_ids.
- harness_status() reports live settings and enabled_tools. Unknown fields are null. It includes no keys or tokens.
- The API runner reports provider, model, language, read_only, approval_mode, computer_use_enabled, browser_use_enabled, connectors_ready, and unity_mcp when available. Its tool list is for the run.
- In MCP these tools are on unityai or, for Claude, gamachine in writable chats and gamachineHarness in read-only chats. MCP status shows that server's tools. Provider, model, language, and read_only are null there. agy side turns do not get these tools.
- These tools only read. Use harness_search before answering questions about Gamachine's tools, settings, or limits.

Sources: Backend/app/harness_notes.py, Backend/app/tools/tool_registry.py, Backend/app/unity_ai_mcp/server.py, Backend/app/unity_ai_mcp/harness_server.py, Backend/app/agentic/agent_runner.py, Backend/app/agent_guide.py.
