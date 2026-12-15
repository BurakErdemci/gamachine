"""Run explicitly with pytest -s. Uses the installed .NET SDK, no live editor or provider."""
import json
import subprocess
from pathlib import Path
from time import perf_counter

import unity_lanes as ul
from agentic import subagents
from tests.test_editorless_lanes import apply, start
from tests.test_lane_audit_fixes import _lanes_idle, lane_env
from tests.test_subagents import _main, env, network_guard
from tools import unity_mcp_tools


async def test_slice(lane_env, tmp_path, monkeypatch):
    env, state = lane_env
    parent = _main(env)
    project = Path(state.proj)
    def dotnet(*args):
        return subprocess.run(["dotnet", *args], capture_output=True, text=True, timeout=20)
    sdk, folder = dotnet("--list-sdks").stdout.splitlines()[-1].split(" [")
    csc = Path(folder.rstrip("]")) / sdk / "Roslyn" / "bincore" / "csc.dll"
    runtime = next(s for s in dotnet("--list-runtimes").stdout.splitlines()
                   if s.startswith("Microsoft.NETCore.App " + sdk.split(".")[0] + "."))
    _, version, folder = runtime.split(" ", 2)
    core = Path(folder.strip("[]")) / version / "System.Private.CoreLib.dll"
    checks = []
    def compile_folder(path):
        assert len(checks) < 5
        t = perf_counter()
        r = dotnet(str(csc), "-nologo", "-target:library", "-nostdlib", "-r:" + str(core),
                   "-out:" + str(tmp_path / "test.dll"), str(path / "Assets" / "Score.cs"))
        checks.append((path.name, r.returncode, round(perf_counter()-t, 3)))
        assert r.returncode == 0 or "CS1525" in r.stdout, (r.stdout, r.stderr)
        return {"verdict": "clean" if r.returncode == 0 else "errors", "diagnostics": r.stdout}
    (project / "Assets" / "Score.cs").write_text("class Score { public int Value => 0; }")
    assert ul._git(state.proj, "add", "Assets/Score.cs").returncode == 0
    assert ul._git(state.proj, "commit", "-m", "Initial score").returncode == 0
    base = ul._git_out(state.proj, "rev-parse", "HEAD")
    t = perf_counter()
    a = await start(env, parent, "code", claimed_files=["Assets/Score.cs"])
    await _lanes_idle()
    lane = Path(ul.lane_dir(state.proj, "code"))
    ready = round(perf_counter() - t, 3)
    assert state.popen_calls == 0 and not (lane / "Library").exists()
    src = lane / "Assets" / "Score.cs"
    src.write_text("class Score { public int Value => ; }")
    assert compile_folder(lane)["verdict"] == "errors"
    h = ul.expected_instance_hash(state.proj)
    monkeypatch.setattr(subagents, "_list_instances", lambda: [{"hash": h, "project": "Bench"}])
    def refresh(name, params, conversation_id):
        assert name == "refresh_unity" and params["unity_instance"] == "Bench@" + h
        assert conversation_id == parent and ul._git_out(state.proj, "rev-parse", "HEAD") == base
        report = compile_folder(project)
        return {"success": True, "result": json.dumps({"success": True, "data": {"compile": report}})}
    monkeypatch.setattr(unity_mcp_tools, "call_unity_tool", refresh)
    t = perf_counter()
    failed = await apply(env, parent, "code", a["operation_id"])
    rollback = round(perf_counter()-t, 3)
    assert failed["kind"] == "apply_failed" and "CS1525" in failed["message"], failed
    assert failed["rollback_unity"]["verdict"] == "clean" and src.exists()
    assert ul._git_out(state.proj, "rev-parse", "HEAD") == base
    src.write_text("class Score { public int Value => 42; }")
    assert compile_folder(lane)["verdict"] == "clean"
    t = perf_counter()
    merged = await apply(env, parent, "code", a["operation_id"])
    applied = round(perf_counter()-t, 3)
    assert merged["result"] == "merged" and not lane.exists(), merged
    assert "42" in (project / "Assets" / "Score.cs").read_text()
    subagents.configure(env.db)
    t = perf_counter()
    replay = await apply(env, parent, "code", a["operation_id"])
    assert replay["result"] == "merged" and len(checks) == 5
    assert ul._git_out(state.proj, "rev-list", "--count", "--first-parent", base + "..HEAD") == "1"
    print(json.dumps(dict(sdk=sdk, editor_launches=state.popen_calls, ready_s=ready, checks=checks,
                          rollback_s=rollback, apply_s=applied, replay_and_verify_s=round(perf_counter()-t,3))))
