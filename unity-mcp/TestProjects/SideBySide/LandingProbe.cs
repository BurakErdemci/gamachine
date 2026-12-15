using MCPForUnity.Runtime.Playtest;
using UnityEngine;

public sealed class LandingProbe : PlaytestCase
{
    public Transform body;
    public int ticks;
    public bool invert;

    protected override void Step()
    {
        if (Steps < ticks) return;
        var pos = body.localPosition;
        bool landed = Mathf.Abs(pos.y - 0.5f) < 0.06f && Mathf.Abs(pos.x) < 0.01f;
        Finish(landed != invert, landed ? "landed" : "missed");
    }
}
