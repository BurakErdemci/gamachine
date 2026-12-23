---
title: How do helpers run side-by-side Unity playtests in one editor?
keywords: side-by-side, parallel, helper, prefab, fixtures, PlaytestCase, run_playtest, isolation, paralel, yan yana, yardımcı, test, sequential, local physics
covers: run_playtest
---
Give each helper a self-contained test prefab. Pass 1–10 ready prefab paths in one run_playtest(fixtures=[...]) call. Separate calls do not join the batch.

## Write the fixture

Put exactly one enabled MCPForUnity.Runtime.Playtest.PlaytestCase subclass on the active prefab root. Keep the test objects under it. Assign body in the Inspector for this example.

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

- Use instance fields, local references, and root-relative measurements. Step starts at Steps == 1. Call Finish(pass, message) for every outcome. Do not hide FixedUpdate. Bound loops so the Unity main thread stays responsive. Each Play session has a 60-second watchdog.
- Parallel fixtures have separate scenes and local 2D and 3D physics. Use gameObject.scene.GetPhysicsScene() or GetPhysicsScene2D(). Pre-place objects under the fixture root.
- The isolation checks include children and inspect compiled code and serialized references. Global state, shared asset references, global physics, or unsupported behaviour can force a solo run. Use play_session for full-game input and play_capture for captures.

## Run the batch

Refresh and confirm compile_status is clean. Start in edit mode with one saved scene, scene and domain reload enabled, and no Prefab Mode or Play Mode Start Scene. Leave the editor alone until the batch finishes.

Pass fixtures such as ["Assets/Playtests/Landing.prefab", "Assets/Playtests/Door.prefab"]. Omit path, glob, and seed_override. Add sequential=true for a solo baseline. If the start reply times out, call action=status with the reported job_id and use results only if the ID matches.

Match data.results by index, even for repeated paths. Read passed, message, steps, mode, and solo_reason when present. A shared failure discards the shared verdicts and reruns each fixture alone. Invalid fixtures fail individually.

Sources: unity-mcp/MCPForUnity/Runtime/Playtest/PlaytestCase.cs, unity-mcp/MCPForUnity/Editor/Tools/Playtest/FixtureRules.cs, unity-mcp/MCPForUnity/Editor/Tools/Playtest/FixtureRunner.cs, unity-mcp/Server/src/services/tools/run_playtest.py.
