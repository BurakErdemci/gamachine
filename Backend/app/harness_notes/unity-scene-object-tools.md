---
title: Which Unity tools find and change scenes, GameObjects, components, prefabs and the editor?
keywords: sahne, nesne, gameobject, bileşen, prefab, editör, kamera, arayüz, scene, component, hierarchy, camera, ui toolkit, play mode, undo, scene visit, ortak editör
covers: manage_scene, find_gameobjects, manage_gameobject, manage_components, manage_prefabs, manage_editor, manage_camera, manage_ui, scene_visit
---
- find_gameobjects finds objects and returns instance IDs. match_mode accepts exact, contains, or prefix.
- manage_scene loads, saves, and inspects scenes and supports templates and additive loading. Save open scene changes before a scene operation that requires it, with the user's consent for their changes.
- Use manage_gameobject for objects, manage_components with action=set_property for component fields, and manage_prefabs for prefab instances and Prefab Mode.
- manage_editor controls play mode and undo or redo. undo_action uses a previous action_id while that action is still the most recent undo step. File changes may be partly undoable or irreversible.
- manage_camera controls cameras, including Cinemachine when installed. manage_ui handles UI Toolkit and requires the ui group or /mcp/full.
- Scene, object, component, prefab and find calls refresh a project changed outside the editor. Approval depends on the action and mode. See approval-modes.

Use scene_visit for your assigned scene in the shared editor. Send up to 60 ordered steps. A successful edit saves only the target and restores the open scenes. It requests a PNG by default.

```json
{
  "action": "edit",
  "target": "Assets/Scenes/Workshop.unity",
  "steps": [
    {"tool": "manage_gameobject", "params": {"action": "create", "name": "Visit Marker"}},
    {"tool": "manage_scene", "params": {"action": "get_hierarchy"}}
  ]
}
```

- For a shared scene, copy it to your own target, edit the copy, then publish. A conflict keeps both.
- Check data.kind. On busy, wait. On user_unsaved, ask the user about the listed scenes. On bad_step, fix the step at data.index. For a lost reply, check action=status with the request_id before sending another edit.

Sources: unity-mcp/manifest.json, unity-mcp/Server/src/services/tools/manage_editor.py, unity-mcp/Server/src/services/tools/scene_visit.py, unity-mcp/MCPForUnity/Editor/Tools/SceneVisit/SceneVisitCommand.cs, Backend/app/agent_guide.py.
