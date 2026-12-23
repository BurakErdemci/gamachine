---
title: How do I play and test the game with play_session, play_step, play_run, game_hooks, run_playtest and manage_input?
keywords: oyna, test, playtest, bot, kare, girdi, tohum, play, session, step, input, hooks, autopilot, seed, capture
covers: play_session, play_step, play_capture, play_run, game_hooks, run_playtest, manage_input
---
These Unity MCP tools let the agent play the game it built. Core and playtest groups are on by default.

- play_session: start, inspect and stop a deterministic paused play session (start pauses on frame 0).
- play_step advances N frames with scripted input, watch and until. Request capture="end" for the last frame or call play_capture while paused.
- play_capture waits for shaders and writes a full PNG at each path (resolution=[width,height], 64..3840 per side). Free and random views default to 1600x900 or the game camera target texture size. Use views for a numbered sheet of up to 12 pictures.
- play_run starts a background job in an active play_session. Use action="wait" to get per-seed results, timing, errors, final state and a final preview. Use action="status", full=true on the same job for timelines and available images before starting another run.
- For speed tests use play_run action="play_bench" (equivalent to start with headless=true). This skips camera lookup, captures and sheet creation in the editor. Compare speed_x and editor_ms_per_frame across seeds. It does not measure player build FPS. Check visuals separately.
- Camera runs report visible motion faults and may include fault captures. If no actor is found, register an actor state hook returning its name or scene path.
- frame_ms describes played editor frames; check trust_reason and busy_with before comparing runs.
- Seeds require a level.restart action hook. play_run seeds UnityEngine.Random, so never seed it from the clock.
- game_hooks: read state hooks and call action hooks the game exposes with [GameHook("name")]; an autopilot hook returns the frame's input, or true while it requests movement directly.
- run_playtest: runs *.playtest.json scenario files, each in a fresh play session. For side-by-side helper tests use fixtures=[...] and read the side-by-side playtest note first.
- manage_input: queues keyboard, mouse, gamepad and UI input into Input System virtual devices; no window focus needed. Call describe first: only game code on the new Input System sees these events; legacy UnityEngine.Input does not (only ui_click works there).
- To write the hooks, a bot or a repeatable run, read unity-game-hooks. For a film with sound, read unity-gameplay-film.
- A bot proves the game works, not that it is fun.

Sources: docs/unity-mcp.md, Backend/app/agent_guide.py, unity-mcp/manifest.json.
