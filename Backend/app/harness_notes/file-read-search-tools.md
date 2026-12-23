---
title: How do read_file, search_in_project, find_files and list_directory work and what are their limits?
keywords: dosya, oku, ara, listele, klasör, satır, read, search, find, list, directory, file, grep, workspace, pagination
covers: read_file, search_in_project, find_files, list_directory
---
The API loop offers these project reads in normal and read-only runs.

- API read_file(file_path) returns text, total_lines, and whether the first 500 lines were truncated. The unityai version is read_file(path, start_line=1, max_lines=500). It accepts 1 to 2000 lines per call and tells you where to continue.
- search_in_project(query, file_extensions) searches text, case-insensitive by default, with up to 30 results by default. Default extensions are .cs, .shader, .compute, .hlsl, .json, .xml, .yaml and .txt.
- find_files(pattern) matches names case-insensitively. The default extensions are .cs and .shader.
- API list_directory(dir_path, extensions) lists files and folders. The optional filter applies to files. unityai list_directory takes path and has no extension filter.
- Use workspace-relative paths. read_file and list_directory refuse paths that resolve outside the workspace. A missing file reports "Dosya bulunamadı".
- unityai provides read_file and list_directory. CLI search is provided by the CLI's own tools.

Sources: Backend/app/tools/file_tools.py, Backend/app/tools/search_tools.py, Backend/app/unity_ai_mcp/tools/file_tools.py, Backend/app/agentic/agent_runner.py.
