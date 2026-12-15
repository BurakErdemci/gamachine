using MCPForUnity.Runtime.Playtest;

public sealed class CounterProbe : PlaytestCase
{
    private static int count;

    protected override void Step() => Finish(++count == 1, "counter must reset");
}
