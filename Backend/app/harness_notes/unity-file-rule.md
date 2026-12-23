---
title: Why was my write to a .meta, scene or prefab file refused?
keywords: meta, sahne, prefab, yaml, reddedildi, yasak, unity dosya kuralı, refused, scene, material, guid, raw text, asset move
covers:
---
Unity owns .meta files and serialized assets in projects with Assets/ and ProjectSettings/.

- File and shell guards refuse writing, creating, deleting, moving, or renaming a .meta file. Losing one can break the asset's GUID and references.
- Do not write scenes, prefabs, materials, or other Unity YAML assets as raw text. Do not remove or move them through raw file operations.
- The guard runs before approval. Auto and Safe Auto both refuse protected operations.
- Use a Unity tool on the asset itself. Use manage_asset to move, rename, or delete it so Unity handles its .meta. Use manage_scene, manage_prefabs, or manage_material to make supported edits.
- The Unity MCP gate also refuses explicit writes to .meta files.

Sources: Backend/app/unity_file_guard.py, unity-mcp/Server/src/services/protection_rules.py, docs/security.md, unity-mcp/Server/src/services/tools/manage_asset.py.
