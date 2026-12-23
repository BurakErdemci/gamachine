---
title: How do I make a place in Unity worth looking at, from the idea to the last look?
keywords: sahne kur, mekan, görünüş, güzel, ışık, malzeme, atmosfer, bölüm tasarımı, scene, level, environment, look, art direction, lighting, material, shader, composition, SceneProgram, Tune, Workshop, random views
covers: play_capture, execute_code
---
This is a way of working that has produced good scenes; take what serves the task and leave the rest.

## When the project already exists
- Look before you plan. Take one sheet with the game's own cameras and some random views, and open it. Find out the render pipeline, how big a door or a person is, where the light comes from and how the existing materials are made. That is the style to continue, unless the person asked for another.
- Keep that sheet. The same views afterwards show what you improved and what you changed by accident.
- Pipeline and renderer assets, volume profiles and common materials are often shared with other scenes. For a look that belongs to one place, use a copy or a local volume.
- Give your part its own prefab beside the person's work. SceneProgram refuses to write over a prefab it did not make.
- See whether an earlier agent left game hooks, custom tools or a builder. Continue with those.

## The idea
- Say it in one sentence in which something happens. "A pretty harbour" is a subject. "A harbour that shut in one morning, with the tables still laid" tells you what to build and what to leave out. If the person gave you the words, use theirs.
- One place, one moment and one decision about light let the effort pile up where it shows.
- Decide early what you cannot do well here (faces, hands, crowds) and let distance, dark or framing carry it. In a game the player turns the camera, so the rules of the place have to do the hiding.

## The program
- `MCPForUnity.Editor.Workshop.Add("SceneProgram")` copies the template into the project. Your builder makes the objects, meshes, materials and lights and saves them as a prefab. The person works on its instance in the scene. Because the objects are saved in the editor, this fits all three scene writing modes.
- One round is one call: `execute_code(refresh=true, code="Rink.Build();", views=["Main Camera", {"eye": [2, 1.7, -6], "look": [0, 1, 0]}, {"random": 4, "seed": 3}])`. Compile errors come back in place of pictures.
- Names are how edits find their object again, so keep them unique and stable. Ask for `placeMissing: true` on the first run only; later it would bring back an instance the person deleted.
- If a run stops because the prefab was edited directly, that edit is probably the person's. Read it and ask before passing `overwrite: true`.
- An unchanged run took under 0.3 s for 1,000 objects and 2 to 3.6 s for 5,000. Several prefabs keep a large place quick.
- `Workshop.Add("Tune")` puts the numbers you keep turning (light, fog, grade, speeds) in a text file that is read again when saved. Without a compile between tries, you will try more. It has run on Windows only; Android and WebGL do not keep StreamingAssets as plain files.

## One view first
- Get a picture early. Agents who wrote for 9 to 22 minutes before the first one called it a bet, even though it worked.
- An order that makes sense, though we have not tested it against others: light, sky and air on plain shapes; then the surface that fills most of the screen; then the hardest thing; then the rest. Weak light makes good models look weak, so models come after it.
- Leave grain, blur, bloom and vignette for last. Turn them off now and then: if the view falls apart, the work is in the light and the surfaces.

## Surfaces and shapes
- Ask what has happened to each thing. Water darkens and smooths, rust follows the path of the water, dirt gathers where nobody walks. Differences with a reason look real; even spacing and equal sizes look made.
- Spend time where things meet the ground: contact shadow, drift, stain. A clean line there reads as a model on a table.
- Form that casts a shadow (a set-back window, a sill, a bevel) comes before texture. Sharp box edges show at two metres.
- How much sky each vertex can see, baked with a few raycasts and used to darken corners, did more for two agents than any texture. One needed 15 lines and a few seconds for a whole town.
- Much of the look in our best scenes came from their own HLSL. Noise computed per pixel can crawl up close; baked into a texture it held still.

## When somebody walks in it
- A still has one front. A player turns round, so the place needs a back, an edge, and an answer to "what if I go there".
- Look from eye height at two metres as well as from afar. Walk close to walls and posts, because those are what push a follow camera around.
- Lamps that were dots in a wide view now light a sleeve, and need range, falloff and shadow for it.

## Look, name, fix
- Look at the picture at full size and finish the sentence "the weakest thing here is ...", as concretely as "the trees are equally tall and equally spaced". Fix that one and take the same view again.
- Then random views with a new seed. They found a sea that ended in mid-air, walls without windows and steps inside a house, none of which showed in the chosen views.
- Run play_run and read `motion_faults`. A walk, a camera or a swinging lamp can be wrong while every still looks fine. If it says `trust: false`, measure the frame time again before you cut the picture down for it.
- If you can ask a helper that does not know your intention, show it the pictures and ask only what looks wrong.
- Stop when the idea reads without explanation and new random views show nothing you would fix first. For a direction only the person can choose, show a picture early.

## Leaving it
- unity-scene-program shows how one program builds a place again without losing the person's edits.
- Save the scene and the project. Tell the person which program builds the place, that their edits on the instance stay, where the numbers are, and what you could not judge, such as sound or how the controls feel in the hand.
- Leave the hooks and instruments you made, with a line on how to use them. The next agent starts from there.

Sources: notes by the agents who built our Unity test scenes (22 Dec 2026), SceneProgram tests in Unity 6000.0 and 6000.6.
