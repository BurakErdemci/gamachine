---
title: What is a read-only run (side question) and which tools are refused in it?
keywords: salt okunur, yan soru, yan sohbet, yazma yok, read only, side question, side chat, refused, readonly, no edits
covers:
---
A read-only run answers a side question. Its tool restrictions apply in every approval mode.

- Offered built-in tools: read_file, search_in_project, find_files, list_directory, capture_unity_screenshot, list_chats, harness_search, harness_read, and harness_status.
- File writes, deletion, shell calls, web_fetch, todo_write, chat mail, team tools, and sharing files or pictures are unavailable in the API loop. A denied call reports "Yan sohbet salt okunur; bu araç reddedildi."
- A Unity tool can be listed even when only some actions are read-only. A call is allowed only if the tool policy recognizes that action as a read.
- Computer use, browser, and connector tools are not registered for read-only runs.
- Read-only Claude omits tools such as Bash, Write and Edit and keeps gamachineHarness. The side question asks for a direct answer and for uncertainty to be stated.
- harness_status reports read_only when the runner supplies it. The MCP server leaves it null.

Sources: Backend/app/agentic/agent_runner.py, Backend/app/providers/claude_sdk_session.py, Backend/app/agentic/side_prompt.py, Backend/app/unity_ai_mcp/server.py, Backend/app/agentic/stdio_toolset.py.
