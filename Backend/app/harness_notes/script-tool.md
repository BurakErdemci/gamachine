---
title: What is run_script and when should I use it instead of direct tool calls?
keywords: betik, script, javascript, kod modu, toplu, paralel, süzme, filtre, sandbox, zaman aşımı, run_script, batch, parallel, filter, timeout, tool budget
covers: run_script
---
run_script runs sandboxed JavaScript and calls Gamachine tools with await tools.<name>({...}). Use it to batch, sequence, or filter several calls. Use direct calls when you need to inspect each result or see an image. Use execute_code for C# in Unity.

- The description lists the tools this chat can call. They can include Unity, local files and shell, chat mail, browser reads, and connectors. Computer use and browser form or download actions stay direct. Scripts receive text from tool results.
- The same approval and safety rules apply as for direct calls. A refusal carrying user feedback can throw an Error. A plain refusal or Stop ends the script. Use the returned call list to see what ran before an error.
- The sandbox has no filesystem, network, process, timer, or require access. It needs a usable app runtime or Node.js.
- The whole run, including discovery, has a limit of up to 600 seconds on Claude and Codex, 150 on agy, and 50 by default on other unityai CLIs. Use the limit in the tool description. At most 200 calls, eight at once, 300 seconds per call, and 64 MiB of memory.
- Await all calls, including Promise.all. Calls that have started are awaited before the reply when time remains. Unawaited calls that have not started are skipped.
- The reply contains the return value, console output, and calls made, within about 6 KB. If it is shortened, look for the full report path under .gamachine/script-runs/ or the app data folder when there is no workspace. Gamachine keeps the newest 50 reports.
- For a custom play-session test, confirm hook names first. Use a bounded loop over play_step and game_hooks, then return only the values you checked.

Sources: Backend/app/script_tool.py, Backend/script_runner/runner.mjs, Backend/app/unity_ai_mcp/server.py, Backend/app/unity_ai_mcp/tools/script_tools.py, Backend/app/unity_ai_mcp/script_server.py.
