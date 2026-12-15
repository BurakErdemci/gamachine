---
title: How do I know whether my C# compiled? What do compile_status, compile_check, refresh_unity and read_console tell me?
keywords: derleme, hata, konsol, temiz, derle, compile, console, errors, verdict, stale, pending, clean, refresh, compile_check, lane, serit, editorless, editorsuz, unity_needed
covers: compile_status, compile_check, refresh_unity, read_console
---
An empty Unity console does not mean a clean compile: it reads 0 errors before and while a compile runs.

- compile_status: read-only, returns the live verdict and never compiles or refreshes.
- Verdicts: clean (compiled and the domain reload finished), errors (last compile failed, with CS code, file, line), compiling, pending (import or reload still running), stale (scripts changed on disk since the last compile started; call refresh_unity), timeout (a wait gave up after 90 s), unknown (could not be read; not the same as clean).
- Only clean means new types can be used.
- Use compile_check for quick feedback in a lane. It snapshots Assets C# and runs csc with the main project's cached Bee editor and player inputs. It reuses compiled packages. Settings, references and platform can be stale, so Unity may disagree in either direction.
- no_errors_found means csc found no errors in the reported checks. errors gives file, line and code for the first failing assembly. Fix the diagnostic or verify it in Unity if the cached inputs look stale. Rerun after edits.
- unity_needed means the check could not finish reliably. Read the reason. Missing Bee data or tools, changed packages, assembly definitions, compiler options or Unity version, unsupported layouts, refused paths or links, a busy slot and timeouts can all cause this.
- Before tests or merge, load these changes in Unity, call refresh_unity and wait for compile_status = clean. Only Unity handles imports, domain reload, Burst and IL post-processing.
- refresh_unity: refreshes the asset database and returns data.compile; call it after writing .cs files with other tools.
- Warnings: compile_status and refresh_unity return warning_count and at most 5 warnings by default; pass include_warnings=true to return all.
- read_console (action get) adds compile_state when the verdict is not clean; read it for messages, not as a pass.
- run_tests and get_test_job are refused while the verdict is not clean (errors and stale answer "compile", the others answer "busy").
- A build blocks Unity: follow it with manage_build action wait.

Sources: docs/unity-mcp.md (Compile verdicts), Backend/app/agent_guide.py, Backend/app/unity_compile_check.py, unity-mcp/manifest.json.
