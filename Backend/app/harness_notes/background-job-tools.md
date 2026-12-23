---
title: How do background commands (run_command background=true, job_status, job_output, job_stop) work?
keywords: arka plan, iş, komut, uzun, sunucu, background, job, long-running, server, output, stop, job id, çalışan işlem
covers: job_status, job_output, job_stop
---
In the API loop, run_command with background=true starts a job and returns a job_id. The usual shell approvals and hard blocks still apply.

- job_status(job_id) returns running, exited, or stopped, with the exit code when available.
- job_output(job_id, tail=4000) returns combined stdout and stderr from the job's last 256 KiB. You can request up to 50,000 characters.
- job_stop(job_id) stops the job's process tree. Ordinary chat Stop and compaction leave jobs running. Deleting the chat stops its jobs.
- A chat can run up to eight jobs at once. The tools only see jobs that belong to the chat.

Sources: Backend/app/agentic/shell_jobs.py, Backend/app/agentic/shell_exec.py, Backend/app/tools/tool_registry.py, Backend/app/routes/conversation_routes.py.
