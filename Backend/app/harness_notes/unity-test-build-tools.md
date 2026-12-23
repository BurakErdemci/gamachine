---
title: Which Unity tools run tests, profile, build and manage packages?
keywords: test, profil, build, paket, derleme, platform, run tests, profiler, package, build player, test framework, job id
covers: run_tests, get_test_job, manage_profiler, manage_build, manage_packages
---
- run_tests starts Unity Test Framework tests and returns a job_id. Poll get_test_job with that id. Unity must confirm a clean compile before starting or reporting a passing run when the installed package supports compile status. run_tests refreshes changed project files first and follows approval-modes.
- manage_profiler controls profiler sessions and reads counters, memory snapshots, and the Frame Debugger. It requires the profiling group or /mcp/full. run_tests and get_test_job require the testing group or /mcp/full.
- manage_build builds players, switches platforms, configures settings, and runs batch builds. Unity is busy during a build. Use action=wait with job_id on the local server. On a remote-hosted server, use action=status.
- manage_packages installs, removes, and embeds packages and configures registries.

Sources: unity-mcp/Server/src/services/tools/run_tests.py, unity-mcp/Server/src/services/tools/manage_profiler.py, unity-mcp/Server/src/services/tools/manage_build.py, unity-mcp/Server/src/services/tools/manage_packages.py, unity-mcp/Server/src/services/registry/tool_actions.py.
