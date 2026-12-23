---
title: How do I write state, action and autopilot hooks, and what does an autopilot return?
keywords: GameHook, hook, kanca, kancası, autopilot, bot, botu, oyunu oynasın, kendi oynasın, dönüş biçimi, girdi biçimi, input format, return format, mouse delta, fare, bakış, look, gamepad, stick, key, axis, button, level.spots, level.restart, actor
covers: game_hooks, play_step, play_run
---
A hook is a static member marked `[GameHook("name")]`: a property or field is state you can read, a method is an action you can call, and the action named `autopilot` returns a list of input events for the current frame.

```csharp
using System.Collections.Generic;
using MCPForUnity.Runtime.Playtest;
using UnityEngine;

public static class Probe {
    static int frame;
    static GameObject Player => GameObject.FindWithTag("Player");

    [GameHook("actor")] public static string Actor => Player ? Player.name : null;
    [GameHook("player.height")] public static float Height => Player ? Player.transform.position.y : 0;
    [GameHook("level.spots")] public static Vector3[] Spots => new Vector3[] { new(0, 1.7f, -6), new(8, 1.7f, 2) };
    [GameHook("player.teleport")] public static void Teleport(Vector3 to) => Player.transform.position = to;
    [GameHook("level.restart")] public static void Restart(int seed) { frame = 0; /* reset the game here */ }

    [GameHook("autopilot")] public static List<object> Autopilot() {
        int f = frame++;
        var input = new List<object> {
            new { key = "w", @do = f % 600 < 500 ? "press" : "release" },
            new { axis = "mouse/delta/x", @do = "press", value = 6 * Mathf.Sin(f * 0.02f) },
        };
        if (f % 90 == 45) input.Add(new { key = "space", @do = "tap" });
        return input;
    }
}
```
It may live in an Editor folder, outside the build. A script under its own asmdef needs a reference to MCPForUnity.Runtime. For one object's data use `GameHooks.State("enemy.count", () => enemies.Count)` in OnEnable and `GameHooks.Unregister` in OnDisable.

Names the tools know: `actor` (state: name or path of the figure motion checks follow), `level.spots` (state: eye positions for random views, at eye height), `level.restart` (action: gets `seed`; needed for seeds in play_run), `autopilot`.

## One input event
Exactly one of `key`, `button`, `axis`, plus `do` (press, release, tap) and an optional `value`. In play_step and play_run also `frame`, counted from 0; an autopilot leaves it out.
- key: `w`, `space`, `leftArrow`, `leftShift`, `digit1`. Not `"1"`: it is read as a number in the key list and presses Space.
- button: `mouse0` left, `mouse1` right, `mouse2` middle, or a gamepad control: `buttonSouth`, `leftShoulder`, `dpad/up`.
- axis: `leftStick/x`, `rightStick/y` (-1 to 1), `mouse/delta/x`, `mouse/scroll/y`, `mouse/position/x`. Always one component, never `leftStick`.

What was pressed stays down until released, sticks too. Tap lasts one frame. Mouse delta and scroll last one frame as well, so a turn needs an event on every frame; position stays. In the autopilot, press what should be held on every frame: it costs nothing and survives the release between runs.

`play_step(frames=60, input=[{"frame": 0, "key": "w", "do": "press"}, {"frame": 0, "axis": "mouse/delta/x", "do": "press", "value": 40}, {"frame": 59, "key": "w", "do": "release"}], capture="end")`

These events reach only the new Input System. If the game reads `UnityEngine.Input`, let the autopilot move the player through the game's own code and return `true`.

## What goes wrong
- **Most failures are the game's own exception inside a hook**, usually a null before the player exists. You see only `hook 'x' threw NullReferenceException`. For the line, call the method in execute_code inside `try` and return `e.ToString()`. One broken state hook also fails `game_hooks get` without names.
- **The bot does nothing, without an error.** It returned one event instead of a list, or play_step ran without `autopilot=true` (play_run has it on). `autopilot_missing` means no such hook.
- **A wrong field name.** play_step says `unknown keys`; an autopilot ignores a field it does not know, so a misspelt `value` quietly becomes 1.
- **`missing argument 'seed'`.** Arguments go by parameter name: `args={"to": [0, 1, 0]}`. Give a default to what may be left out.
- **The hook is not in the list.** Read `problems` in `game_hooks list`: the member must be static.
- **More than 20 state hooks.** play_run watches them all by default and refuses; name some in `watch`.
- **The second run differs.** play_run without seeds does not call level.restart, so your own counters carry on.

Sources: unity-mcp/MCPForUnity/Runtime/Playtest (GameHooks, PlaytestInput, PlaytestDriver), Server/src/services/tools/play_step.py and play_run.py, Input System 1.x source.
