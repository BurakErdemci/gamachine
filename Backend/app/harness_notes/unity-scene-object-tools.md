---
title: Which Unity tools find and change scenes, GameObjects, components, prefabs and the editor?
keywords: sahne, nesne, gameobject, bileşen, prefab, editör, kamera, arayüz, scene, component, hierarchy, camera, ui toolkit, play mode, undo
covers: manage_scene, find_gameobjects, manage_gameobject, manage_components, manage_prefabs, manage_editor, manage_camera, manage_ui, scene_visit
---
These tools require a Unity MCP connection. Scene and object commands usually act on what is open in the Editor.

- find_gameobjects: find objects by criteria; use the returned instance IDs. match_mode exact, contains or prefix.
- manage_scene: load, save, hierarchy query, multi-scene editing, templates, validation. Save open scenes before code or menu items that rebuild scenes, or an unsaved-scene dialog blocks Unity.
- manage_gameobject, manage_components (action set_property), manage_prefabs: create, modify, parent, delete, instantiate, unpack.
- manage_editor: editor state, play mode, preferences, undo and redo; undo_action reverts one agent action by its action_id while it is still the latest undo step.
- manage_camera: cameras including Cinemachine; manage_ui: UI Toolkit (UXML, USS, UIDocument).
- manage_scene, find_gameobjects, manage_gameobject, manage_components and manage_prefabs first refresh a project changed outside the Editor. In balanced mode only their critical actions (deletes, removes, moves, renames and the others the tool ledger marks critical) open a card; auto mode shows none (see approval-modes).
- manage_ui is in the opt-in ui group, so it is listed only when that group is enabled or on /mcp/full.
- Every mutating call is one named Unity undo step; file operations are not fully undoable.

Use `scene_visit` to edit your assigned scene while other helpers work in the same editor. Send all steps together. Unity saves only the target, restores the user's open scenes, and returns a picture to review before your next visit.

Example `scene_visit` arguments that create a marker and inspect the resulting hierarchy:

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

- For a shared scene, `copy` it to your own target, edit the copy, and `publish` it back. A `conflict` leaves both scenes intact.
- Use `data.kind` to choose your next action. For `busy`, wait and retry. For `user_unsaved`, ask the user about the listed scenes. For `bad_step`, fix the step at `data.index` before retrying.

Sources: unity-mcp/manifest.json, docs/unity-mcp.md, docs/security.md, Backend/app/agent_guide.py.
