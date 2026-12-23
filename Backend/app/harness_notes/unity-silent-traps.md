---
title: Why does Unity not show, play or keep what I set, without any error?
keywords: sessiz hata, görünmüyor, etkisiz, ayarım işe yaramıyor, ayar değişmiyor, bloom yok, eski resim, donmuş poz, siyah leke, görünmez duvar, silent, no error, no effect, missing, post-processing, stale, frozen pose, NaN, invisible wall, lightmap, burst
covers: play_capture, manage_graphics
---
Each of these cost one of our agents time because Unity said nothing, or said it only in a log. Most were met once, in Unity 6 with URP.

Read `no_effect` in the capture first: it catches several of them. A quick test of your own: push the setting to an extreme. If the picture stays the same, the setting is not reaching it.

## The picture
- **Bloom, tone mapping and depth of field are missing.** The URP renderer asset had an empty `postProcessData`, so URP skipped them all. Setting the volume weight to 0 changed nothing, which gave it away. Assign the data on the renderer asset, and check that the camera has post-processing on.
- **The scene looks different after reopening.** `shadowDistance` and its neighbours live on the shared pipeline asset, not in the scene. A builder set it after `OnEnable`, so the fresh scene and the reopened one used different values. Set it where both paths run, remember that other scenes share the asset, and compare a picture after reopening. The eye missed this one; a pixel comparison did not.
- **A skinned figure keeps one pose over several pictures.** `forceMatrixRecalculationPerRender` is not saved with the scene, and without it pictures drawn in the same editor frame share a pose. Set it from a component at runtime. Before you repair a walk, check that the picture is not what is wrong.
- **Black spots or missing pieces.** `Vector3.normalized` returns zero for vectors shorter than 1e-5, and a shader turned that zero into NaN. Check the length before you normalise, in C# and in HLSL.
- **Shader globals fall back to nothing.** They are lost with every domain reload and scene load, and a global texture also dropped out after saving: the reflections were gone, and turning up their strength did nothing. Set them again in `OnEnable` or each frame, not once from the builder.
- **The second UV channel holds the first one.** A mesh without uv1 was handed uv0. If your shader reads uv1, write it on every mesh, or put a mark in it that the shader can test.
- **The picture is an old one.** On a busy graphics card Unity gave up waiting and handed back the previous picture. play_capture now draws a fresh one or fails; your own render code has no such check. Two identical pictures from different views are the sign.

## Meshes, light and terrain
- **A mesh in use turns into a sawtooth mix.** `EditorUtility.CopySerialized` onto it left half old, half new data. Clear the mesh and set each channel by name, or use `level.Mesh` in SceneProgram, which keeps the asset's identity.
- **Baked light stays where the wall used to be.** After geometry moved, the old lightmap stayed bound. Bake again after the last change of shape.
- **Sculpting on an instance disappears.** The heights live in the shared TerrainData asset, so the next run of the program overwrites them. Before sculpting, duplicate that asset, assign the copy to both Terrain and TerrainCollider on the instance, and save the scene.

## Bodies and physics
- **An invisible wall.** A collider was centred wrong and stood three metres above the quay. No picture shows that. Random views in play_capture name solid things that are not drawn; walking into them finds the rest.
- **The player walks through or under a surface.** Rays meet a MeshCollider sheet from one side only. Add the back faces, or use a box where a box will do.
- **Physics queries answer for the old positions.** In edit mode, call `Physics.SyncTransforms()` after moving things and before a raycast or overlap.

## Code, sound and speed
- **A Burst job is suddenly slow.** One `bool` in a struct made Burst refuse the job; the plain version ran instead and only the log said so. With an int the step went from 15 ms to 2.4 ms, for a finer cloth. Read the log after adding a job.
- **Work put off with `EditorApplication.delayCall` never starts.** In an editor in the background nothing ran it for minutes. Call the work directly in execute_code; it may take up to 235 s. Split longer work into several calls.
- **`a ?? b` returns a destroyed or missing object.** `??` does not use Unity's own idea of null. Write `a ? a : b`.
- **A recorded film has no sound.** `AudioRenderer` reported that it had started in a player build and then gave only zero samples. Measure the level of the file. That agent mixed the sound itself. In the editor it does give sound: see unity-gameplay-film.
- **The frame time is bad for no reason.** Four of seven measurements were spoiled by other programs on the machine: the slowest 1 % read 24.8 fps, and 94.1 on the same build minutes later. When play_run says `trust: false`, measure again.

## What is kept and what is not
- **Undo does not bring a file back.** It covers the scene, not a prefab or mesh that a program wrote. Use `SceneProgram.Restore(path)` or version control.
- **A prefab saved in Play stays changed after Play.** Only scene objects return to their old state. Write assets in edit mode.
- **A child of a prefab instance does not move to another parent.** Unity refused it in our tests. Change the parent in the program; position and values set by hand survive that.

Sources: notes by the agents who built our Unity test scenes (22 Dec 2026), SceneProgram tests in Unity 6000.0 and 6000.6.
