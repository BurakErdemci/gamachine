---
title: How do helpers run side-by-side Unity playtests in one editor?
keywords: side-by-side, parallel, helper, prefab, fixtures, PlaytestCase, run_playtest, isolation, paralel, yan yana, yardımcı, test
covers: run_playtest
---
Give each helper a self-contained test prefab. The main agent or a helper submits 1–10 ready prefab paths in one run_playtest call. Separate calls do not join a batch.

## Write the fixture

Put exactly one enabled MCPForUnity.Runtime.Playtest.PlaytestCase subclass on the active prefab root. Keep the tested objects under it. Example for a falling body and a floor under the same root (assign body in the Inspector).

```csharp
using MCPForUnity.Runtime.Playtest;
using UnityEngine;

public sealed class LandingCase : PlaytestCase
{
    public Transform body;
    protected override void Step()
    {
        if (Steps == 100)
            Finish(Mathf.Abs(body.localPosition.y - 0.5f) < 0.06f, "Landing height at tick 100");
    }
}
```

- Use instance fields, local references and root-relative measurements. Step runs once per fixed tick, starting at Steps == 1. Call Finish(pass, message) on every outcome. Never hide FixedUpdate. Update, LateUpdate and On callbacks force a solo run, even on children. An On-prefixed helper returning a value type or string can share if its code passes the same checks. Bound loops and finish well inside 60 real seconds.
- Each parallel test owns a scene with local 2D and 3D physics. Query gameObject.scene.GetPhysicsScene() or GetPhysicsScene2D(). The runner simulates them. Avoid static Physics/Physics2D queries. Pre-place objects under the root. Dynamic spawning needs a solo run and parenting to the fixture.
- Apply these rules to all children and game scripts. No global searches, Camera.main, shared assets or mutable statics, singletons, global GameHooks, input, Random, global clocks, timeScale, gravity, scene changes, file writes or persistent objects. Use the existing JSON or play_session tools for full-game hooks, captures and input.

## Submit and read

After changes are in the same project, refresh and check compile_status. Use edit mode with one saved clean scene, scene and domain reload enabled, no Prefab Mode or Play Mode Start Scene. Leave the editor alone until the batch ends.

```json
{"fixtures":["Assets/Playtests/Landing.prefab","Assets/Playtests/Door.prefab"]}
```

Use run_playtest with that argument object. Omit path, glob and seed_override. Add "sequential": true for a baseline. If Gamachine times out, pass the reported job_id with action=status. The ID identifies the request even if acceptance is unknown. Unity keeps only the latest job. Trust results only when data.job_id matches the original request. Older servers assign their own ID, so a timeout without an ID leaves the outcome unknown.

Match data.results by zero-based index, including repeated paths. Check passed, message, steps, mode and solo_reason. The runner checks compiled behaviours and references before grouping. Unknown calls and unsupported components run solo in fresh Play sessions. A shared error or stall discards group verdicts and retries each alone. Invalid fixtures fail individually. This is for trusted project code. The watchdog requires a responsive Unity main thread.

Sources: unity-mcp/MCPForUnity/Runtime/Playtest/PlaytestCase.cs, unity-mcp/MCPForUnity/Editor/Tools/Playtest/FixtureRules.cs, unity-mcp/MCPForUnity/Editor/Tools/Playtest/FixtureRunner.cs, unity-mcp/Server/src/services/tools/run_playtest.py.
