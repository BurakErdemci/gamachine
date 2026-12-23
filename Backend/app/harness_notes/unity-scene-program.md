---
title: How do I build a prefab or scene from code with the SceneProgram template, and update it without losing hand edits?
keywords: SceneProgram, şablon, şablonu, editör programı, kodla kur, sahneyi koddan kur, prefab, builder, editor script, template, Workshop, Put, Need, Mesh, Restore, overwrite, placeMissing, hand edit, elle düzenleme, geri al, Tune
covers: execute_code
---
SceneProgram is an editor class that builds a prefab from your code and, on every later run, changes that same prefab in place, so the person's edits on the instance in the scene survive.

It pays off when you will build the same thing many times: a place, a set of props, generated meshes. For one lamp, or a prefab the team already keeps by hand, use the plain tools; the program refuses prefabs it did not make.

## The smallest program
`return MCPForUnity.Editor.Workshop.Add("SceneProgram");` copies it to Assets/Editor. A copy that is already there is left alone. Then write your builder beside it:
```csharp
public static class Rink {
    public static string Build() => SceneProgram.Run("Assets/Rink.prefab", level => {
        var lights = level.Put("Lights");
        var lamp = level.Put("Lamp", Vector3.up * 3, parent: lights);
        level.Need<Light>(lamp).intensity = 4;
        var ice = level.Put("Ice");
        level.Need<MeshFilter>(ice).sharedMesh = level.Mesh("Surface", MakeSheet());  // your method, returns a new Mesh
        level.Need<MeshRenderer>(ice).sharedMaterial = AssetDatabase.LoadAssetAtPath<Material>("Assets/Ice.mat");
    });
}
```
Run it in edit mode: `execute_code(refresh=true, code="return Rink.Build();", views=["Main Camera"])`. The first run also places an instance in the open scene; saving the scene is up to you.

- **Put(name, position, rotation, scale, source, parent)** makes or finds an object. The name is its identity: unique in the whole prefab, and a new name means a new object. Positions are local. `source` nests another prefab.
- **Need<T>(node)** gets or adds a component. Use it, not AddComponent, so the program knows the component is its own. It gives one of each type; a second BoxCollider needs a second Put.
- **Mesh(name, draft)** saves a new Mesh beside the prefab (Rink.Surface.asset) and keeps its identity between runs. Materials are not saved for you: make them assets first.
- What you stop calling Put or Need for is removed, unless somebody edited it or something refers to it.

## Reading the report
- `Made`, `Changed`, `Removed`: counts and names. All zero means nothing was written.
- `Lamp: position, Light.intensity`: hand edits on the instance. They win over your numbers, so if a new value does not show in the scene, look for it here first.
- `Lamp: referenced`: something else points at it, so it will not be removed.
- `added without Need` / `added without Put`: you went around the program. Change that line.
- `No longer in the program, kept because ...`: you dropped it, an edit or a reference holds it.
- `Warning: instance absent, open ...`: values were updated, but nothing is removed until that scene is open.
- `No retirement: cannot verify edits in X`: asset X uses this prefab and could be hiding edits. Remove that link, or leave the old objects.
- `Kept X: source changed`: give the new source a new name.

## When it refuses
- `Untracked or edited prefab`: the prefab file changed outside the program, or its .meta did not travel with it. Read the difference, move what is worth keeping into the code, and ask the person. Only then `overwrite: true`: it skips this check, and objects the code does not name can go. The replaced version is kept for Restore.
- `Save or discard unsaved changes in Prefab Mode`: discard if the changes are yours. Saving them makes a direct edit, which brings the refusal above.
- `Prefab moved. Use ...`: put the new path in your code.
- `Unowned mesh`: a file with that name is not the program's. Choose another mesh name.

`SceneProgram.Restore("Assets/Rink.prefab")` brings back the version before the last write, and `versionsBack: 2` the one before that. Five are kept in Library/SceneProgram, which is usually not in version control. It refuses with `Restore would lose edits` when a hand edit sits on something the old version lacks.

For numbers you keep turning, `Workshop.Add("Tune")`: lines like `speed 4` in StreamingAssets/tune.txt, read with `Tune.F("speed")`. Call `Tune.Refresh(true)` first in an editor program. A name starting with `_` becomes a shader global.

Sources: unity-mcp/MCPForUnity/Templates~/SceneProgram.cs and Tune.cs, Editor/Workshop.cs, WorkshopTests.cs.
