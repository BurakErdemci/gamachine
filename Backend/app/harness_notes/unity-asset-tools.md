---
title: Which Unity tools create or edit assets, materials, shaders, textures, animation, physics and effects?
keywords: varlık, materyal, shader, doku, animasyon, fizik, parçacık, asset, material, texture, sprite, fbx, vfx, probuilder, graphics, scriptable object, GUID
covers: manage_asset, manage_scriptable_object, manage_fbx, manage_material, manage_shader, manage_texture, manage_graphics, manage_sprite, manage_vfx, manage_probuilder, manage_animation, manage_physics
---
- manage_asset creates, edits, searches, moves, renames, and deletes assets through Unity. Use it to keep each asset with its .meta.
- manage_scriptable_object edits ScriptableObjects. manage_fbx configures rigs, avatars, and clips. manage_material edits materials. manage_texture builds textures, manage_sprite works on sheets and animation, and manage_probuilder edits meshes.
- manage_graphics works with volumes, post-processing, lighting, render stats, and URP settings. manage_vfx edits particles, trails, and effects.
- manage_animation controls Animators, controllers, and clips. manage_physics handles 2D and 3D physics settings, collisions, materials, joints, and queries.
- The animation group holds manage_fbx, manage_animation, and manage_sprite. The vfx group holds manage_shader, manage_texture, and manage_vfx. manage_probuilder and manage_scriptable_object need probuilder and scripting_ext respectively. See unity-connection-states for tool availability.
- Write shader source and C# mesh code with the normal code tools. Unity YAML assets use Unity tools. See unity-file-rule.
- If Unity refuses to update a prefab because it has unsaved Prefab Mode edits, ask the user what to keep.

Sources: unity-mcp/manifest.json, unity-mcp/Server/src/services/tools, unity-mcp/MCPForUnity/Editor/Tools/Prefabs/ManagePrefabs.cs, docs/security.md.
