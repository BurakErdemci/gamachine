---
title: How do web_fetch and todo_write work?
keywords: web, sayfa, oku, adres, url, yapılacaklar, görev listesi, plan, fetch, page, todo, tasks, redirect, yönlendirme
covers: web_fetch, todo_write
---
These tools are built into the API loop.

- web_fetch(url, max_chars) reads a public HTTP(S) page as text. HTML is converted to text. The default limit is 20,000 characters, up to 200,000. The result notes truncation.
- Loopback, Gamachine ports, private network addresses, link-local and metadata addresses are refused, including after redirects. The tool sends no login cookies and refuses binary files. For search, use a search tool your provider offers or browser_search if enabled.
- todo_write(items) replaces the chat's in-memory task list and returns it. Send the full list of up to 200 items, each with content and status: pending, in_progress, or completed. At most one can be in_progress.

Sources: Backend/app/agentic/web_fetch.py, Backend/app/agentic/todo_list.py, Backend/app/browser_use/policy.py, Backend/app/tools/tool_registry.py.
