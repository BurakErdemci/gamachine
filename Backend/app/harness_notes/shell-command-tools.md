---
title: How do run_command, bash, run_terminal_command and execute_shell_command work?
keywords: terminal, komut, kabuk, çalıştır, shell, bash, command, run, git, onay, timeout, safe auto, arka plan
covers: run_command, bash, run_terminal_command, execute_shell_command
---
The API loop uses run_command. CLI sessions with unityai get bash, run_terminal_command and execute_shell_command, which share one handler.

- Recognized read-only commands run as arguments without a shell. Other commands run as a shell string if allowed. Safe Auto asks for critical commands. Auto skips the approval card.
- The CLI handler routes recognized file writes to the file-write gate. It refuses empty content and protected secret files.
- Shell calls that trigger the protected Unity file rule are refused in every mode. See unity-file-rule and approval-modes.
- API foreground results include stdout, stderr and exit_code. Output can make success true even with a nonzero exit code, so check exit_code. Foreground calls time out after 300 seconds.
- API run_command can start a background job. See background-job-tools. Read-only runs refuse shell commands.

Sources: Backend/app/tools/file_tools.py, Backend/app/unity_ai_mcp/tools/bash_tool.py, Backend/app/agentic/shell_exec.py, Backend/app/agentic/agent_runner.py, Backend/app/tools/tool_registry.py.
