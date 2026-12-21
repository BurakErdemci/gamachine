"""Regression cases for replaying a Unity build without starting the editor."""

import asyncio
import hashlib
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import unity_compile_check as ucc
from .test_unity_compile_check import (
    create_unityai_server, _backdate, _make_dir_link, _make_fake_project, _make_lane_pair, _ok_runner, _patch_fake_hub,
)


@pytest.fixture
def project(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    root = _make_fake_project(tmp_path / "Main")
    _backdate(root)
    return root


def _responses(root, name="Assembly-CSharp"):
    return sorted((root / "Library/Bee/artifacts").glob(f"*.dag/{name}.rsp"))


def _refuse(root):
    calls = []
    result = ucc.compile_check(str(root), runner=_ok_runner(calls))
    assert result.verdict == "unity_needed" and not calls, result.format_text()
    return result.reason


def _editor_only(root, reason):
    result = ucc.compile_check(str(root), runner=_ok_runner())
    assert result.verdict == "no_errors_found", result.format_text()
    assert result.targets_checked == ["editor"]
    assert "player target was skipped" in result.note
    assert reason in result.note
    assert "UnityEditor calls in runtime code" in result.note


@pytest.mark.parametrize("setting", [
    "activeInputHandler: 2", "apiCompatibilityLevel: 3",
    "additionalCompilerArguments:\n    Standalone: -warnaserror+", "futureCompilerOption: 1",
])
def test_settings_changed_since_only_player_build(project, setting):
    settings = project / "ProjectSettings/ProjectSettings.asset"
    settings.write_text("PlayerSettings:\n  " + setting + "\n")
    os.utime(_responses(project)[0], None)
    os.utime(_responses(project, "Assembly-CSharp-Editor")[0], None)
    _editor_only(project, "changed after its last Unity player compile")


@pytest.mark.parametrize("key", ["Android", "1", "Standalone"])
def test_cached_define_removed(project, key):
    settings = project / "ProjectSettings/ProjectSettings.asset"
    settings.write_text(f"PlayerSettings:\n  scriptingDefineSymbols:\n    {key}: OLD\n")
    for rsp in _responses(project):
        rsp.write_text(rsp.read_text() + "-define:OLD\n")
    _backdate(project)
    settings.write_text("PlayerSettings:\n  scriptingDefineSymbols: {}\n")
    _refuse(project)


@pytest.mark.parametrize("key,asm_only", [("Android", False), ("Standalone", True), ("1", True)])
def test_missing_platform_define_even_with_matching_times(project, key, asm_only):
    settings = project / "ProjectSettings/ProjectSettings.asset"
    settings.write_text(f"PlayerSettings:\n  scriptingDefineSymbols:\n    {key}: WANTED\n")
    for rsp in _responses(project):
        if key == "Android":
            rsp.write_text(rsp.read_text() + "-define:UNITY_ANDROID\n")
        if asm_only:
            rsp.rename(rsp.with_name("Game.rsp"))
    if asm_only:
        (project / "Assets/Game.asmdef").write_text('{"name":"Game"}')
        _responses(project, "Assembly-CSharp-Editor")[0].unlink()
    _backdate(project)
    _refuse(project)


@pytest.mark.parametrize("flag", ["-d:UNITY_EDITOR", "-nologo -define:UNITY_EDITOR", '/D:"X;UNITY_EDITOR"'])
def test_player_define_spelling(project, flag):
    player = _responses(project)[1]
    player.write_text(player.read_text() + flag + "\n")
    _editor_only(project, "no player Bee response files")


@pytest.mark.parametrize("deleted", [False, True])
def test_response_option_must_have_a_current_source(project, deleted):
    csc = project / "Assets/CSC.rsp"
    csc.write_text("-define:EXTRA\n")
    if deleted:
        for rsp in _responses(project):
            rsp.write_text(rsp.read_text() + csc.read_text())
        csc.unlink()
    _backdate(project)
    _refuse(project)


def test_subsecond_manifest_change(project):
    manifest = project / "Packages/manifest.json"
    stamp = manifest.stat().st_mtime + 0.25
    manifest.write_text('{"dependencies":{}}')
    os.utime(manifest, (stamp, stamp))
    assert "manifest" in _refuse(project)


@pytest.mark.parametrize("change", ["duplicate", "delete", "last_source", "rename"])
def test_cached_assembly_must_still_belong_to_project(project, change):
    core = project / "Assets/Core"
    core.mkdir()
    definition = core / "Core.asmdef"
    definition.write_text('{"name":"Core"}')
    source = core / "Core.cs"
    source.write_text("class Core {}")
    for rsp in _responses(project):
        rsp.with_name("Core.rsp").write_text('-target:library\n"Assets/Core/Core.cs"\n')
        rsp.with_name("Core.ref.dll").write_bytes(b"cached")
        rsp.write_text(rsp.read_text() + f'-r:"Library/Bee/artifacts/{rsp.parent.name}/Core.ref.dll"\n')
    if change == "duplicate":
        extra = project / "Assets/Extra"
        extra.mkdir()
        (extra / "Duplicate.asmdef").write_text(definition.read_text())
        (extra / "Extra.cs").write_text("class Extra {}")
    elif change == "rename":
        definition.write_text('{"name":"Renamed"}')
        for rsp in _responses(project, "Core"):
            rsp.with_name("Renamed.rsp").write_text(rsp.read_text())
    else:
        source.unlink()
        if change == "delete":
            definition.unlink()
    _backdate(project)
    _refuse(project)


@pytest.mark.parametrize("rel", ["Assets/Plugins/Lib.dll.meta", "Packages/pkg/Api.asmdef.meta"])
def test_changed_import_metadata(monkeypatch, tmp_path, rel):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    for root in (lane, ref):
        path = root / rel
        path.parent.mkdir()
        path.write_text("guid: original\n")
    _backdate(ref)
    (lane / rel).write_text("guid: changed\n")
    assert rel in _refuse(lane)
    (ref / rel).write_text("guid: changed\n")
    assert rel in _refuse(lane)


def test_local_package_checkout(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    for root, eol in [(ref, b"\r\n"), (lane, b"\n")]:
        (root / "Packages/manifest.json").write_text('{"dependencies":{"local":"file:../Local"}}')
        (root / "Local").mkdir()
        (root / "Local/README.md").write_bytes(b"Docs" + eol)
        (root / "Local/Script.cs").write_bytes(b"class Script {}" + eol)
    _backdate(ref)
    assert ucc.compile_check(str(lane), runner=_ok_runner()).verdict == "no_errors_found"
    (lane / "Local/Script.cs").write_text("broken")
    _refuse(lane)


@pytest.mark.parametrize("rc", [0, 1])
def test_error_range_keeps_start_even_on_success_exit(project, rc):
    def runner(cmd, **kwargs):
        assert "/utf8output" in cmd
        return rc, "Assets/Scripts/Player.cs(2,3,2,8): error CS1525: invalid term", 0, False

    result = ucc.compile_check(str(project), runner=runner)
    assert result.verdict == "errors"
    diag = result.diagnostics[0]
    assert (diag["file"], diag["line"], diag["col"]) == ("Assets/Scripts/Player.cs", 2, 3)


def test_diagnostics_resolve_linked_temp_root(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    if not _make_dir_link(link, real):
        pytest.skip("directory links unavailable")
    try:
        diags = ucc.parse_diagnostics(
            f"{real / 'Assets/Code.cs'}(5,3): error CS1002: ; expected",
            source_root=str(link), assembly="Game", target="editor",
        )
        assert diags[0]["file"] == "Assets/Code.cs"
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


@pytest.mark.parametrize("language", ["en", "tr"])
@pytest.mark.parametrize("state", ["connected", "off"])
def test_shared_guide_does_not_require_a_tool_missing_from_claude(language, state):
    import agent_guide

    guide = agent_guide.compose(language, project_open=True, unity_state=state)
    assert "compile_check" not in guide
    assert "compile_status" in guide and "no_errors_found" in guide


@pytest.mark.parametrize("locked", [True, False])
def test_temp_cleanup_preserves_result_and_retries_after_unlock(project, locked):
    roots = []
    handles = []

    def runner(cmd, cwd, **kwargs):
        root = Path(cwd).parent
        roots.append(root)
        file = Path(kwargs["env"]["DOTNET_CLI_HOME"]) / f"cache-{len(roots)}"
        if locked:
            handles.append(file.open("wb"))
        else:
            file.write_bytes(b"cache")
            file.chmod(stat.S_IREAD)
        return 0, "", 0, False

    try:
        result = ucc.compile_check(str(project), runner=runner)
    finally:
        for handle in handles:
            handle.close()
    assert result.verdict == "no_errors_found"
    deadline = time.monotonic() + 3
    while roots[0].exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not roots[0].exists()


def test_deadline_stops_snapshot_before_another_slow_copy(project, monkeypatch):
    now = 0
    copies = []
    snapshot = ucc._snapshot_source

    def slow_copy(*args):
        nonlocal now
        copies.append(args[1])
        now += 4
        snapshot(*args)

    monkeypatch.setattr(ucc.time, "monotonic", lambda: now)
    monkeypatch.setattr(ucc, "_snapshot_source", slow_copy)
    result = ucc.compile_check(str(project), timeout_s=5, runner=_ok_runner())
    assert result.verdict == "unity_needed" and "timed out" in result.reason
    assert len(copies) == 1


def test_deadline_stops_scan_before_snapshot(project, monkeypatch):
    now = 0
    copies = []
    scan = ucc._walk_files

    def slow_scan(*args):
        nonlocal now
        now += 6
        return scan(*args)

    monkeypatch.setattr(ucc.time, "monotonic", lambda: now)
    monkeypatch.setattr(ucc, "_walk_files", slow_scan)
    monkeypatch.setattr(ucc, "_snapshot_source", lambda *args: copies.append(args))
    result = ucc.compile_check(str(project), timeout_s=5, runner=_ok_runner())
    assert result.verdict == "unity_needed" and "timed out" in result.reason
    assert not copies


def test_interrupt_reaps_compiler_without_job(tmp_path, monkeypatch):
    spawned = []

    class Interrupted(subprocess.Popen):
        def communicate(self, *args, **kwargs):
            if self.args[0] != sys.executable:
                return super().communicate(*args, **kwargs)
            spawned.append(self)
            raise KeyboardInterrupt

    monkeypatch.setattr(ucc.process_tree, "new_job_object_for", lambda proc: None)
    monkeypatch.setattr(subprocess, "Popen", Interrupted)
    sleeper = tmp_path / "wait.py"
    sleeper.write_text("import time\ntime.sleep(10)\n")
    try:
        with pytest.raises(KeyboardInterrupt):
            ucc._run_csc([sys.executable, str(sleeper)], cwd=str(tmp_path), env=dict(os.environ), timeout_s=5)
        proc, = spawned
        assert proc.poll() is not None and proc.stdout.closed
    finally:
        for proc in spawned:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=3)
            proc.stdout.close()


def test_mcp_cancel_waits_for_process_slot_and_directory(project, monkeypatch):
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(ucc, "_COMPILE_SEMAPHORE", sem)
    original = subprocess.Popen
    spawned = []
    sleeper = project / "wait.py"
    sleeper.write_text("import time\ntime.sleep(10)\n")
    mcp = create_unityai_server(str(project))

    def launch(cmd, **kwargs):
        assert Path(cmd[0]).stem == "dotnet"
        assert cmd[1] == "exec" and Path(cmd[2]).name == "csc.dll"
        assert "/utf8output" in cmd
        proc = original([sys.executable, str(sleeper)], **kwargs)
        spawned.append((proc, Path(kwargs["cwd"]).parent))
        return proc

    async def cancel():
        task = asyncio.create_task(mcp.call_tool("compile_check", {}))
        try:
            for _ in range(250):
                if spawned or task.done():
                    break
                await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            (proc, root), = spawned
            assert proc.poll() is not None and proc.stdout.closed
            assert not root.exists()
            assert sem.acquire(blocking=False)
            sem.release()
        finally:
            for proc, _ in spawned:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=3)

    monkeypatch.setattr(subprocess, "Popen", launch)
    asyncio.run(cancel())


def test_newer_response_cannot_mask_stale_sibling(project):
    settings = project / "ProjectSettings/ProjectSettings.asset"
    settings.write_text("PlayerSettings:\n  activeInputHandler: 2\n")
    for rsp in _responses(project):
        os.utime(rsp, None)
    assert "editor" in _refuse(project)


def _record_unity_inputs(project, dag, runtime_symbols, editor_symbols=()):
    bee = project / "Library/Bee"
    assemblies = []
    for rsp in (bee / "artifacts" / dag).glob("*.rsp"):
        symbols = editor_symbols if rsp.stem.endswith("-Editor") else runtime_symbols
        with rsp.open("a") as stream:
            stream.writelines(f"-define:{symbol}\n" for symbol in symbols)
        for name in ("Physics", "UI"):
            assemblies.append({
                "Name": name + rsp.stem,
                "SourceFiles": [f"Packages/{name}/Code.cs"],
                "Defines": [*symbols, f"HAS_{name}"],
            })
    data = {"ScriptCompilationBuildProgram.Data.ScriptCompilationData": {"Assemblies": assemblies}}
    (bee / (dag.removesuffix(".dag") + "-inputdata.json")).write_text(json.dumps(data))


def test_unity_injected_symbols_follow_target_and_assembly_profile(project):
    runtime = ["CSHARP_7_3_OR_NEWER", "ENABLE_AUDIO", "PLATFORM_STANDALONE_WIN", "NETSTANDARD2_1"]
    editor = ["UNITY_EDITOR_64", "UNITY_EDITOR_ONLY_COMPILATION", "NET_UNITY_4_8", "ENABLE_AUDIO"]
    _record_unity_inputs(project, "abcd1111.dag", runtime + ["UNITY_EDITOR_64"], editor)
    _record_unity_inputs(project, "efgh2222.dag", runtime + ["ENABLE_ENGINE_FEATURE"])
    _backdate(project)
    result = ucc.compile_check(str(project), runner=_ok_runner())
    assert result.verdict == "no_errors_found", result.reason
    assert result.targets_checked == ["editor", "player"]

    # A package version define, a user flag with an engine-like name and
    # symbols from the wrong compilation profile must not become defaults.
    player = _responses(project)[1]
    original = player.read_text()
    for symbol in ("HAS_Physics", "ENABLE_MY_FEATURE", "UNITY_EDITOR_64", "NET_UNITY_4_8"):
        player.write_text(original + f"-define:{symbol}\n")
        _backdate(project)
        _editor_only(project, f"unverified defines: {symbol}")


def test_player_settings_resaved_unchanged_before_editor_build(project, monkeypatch):
    settings = project / "ProjectSettings/ProjectSettings.asset"
    original = settings.read_bytes()
    oid = hashlib.sha1(b"blob %d\0" % len(original) + original).hexdigest()
    player_time = int(_responses(project)[1].stat().st_mtime)
    (project / ".git").mkdir()
    record = f":100644 100644 {'0' * 40} {oid} M\tProjectSettings/ProjectSettings.asset"
    recorded_at = player_time - 100

    def history(root, *args, **kwargs):
        assert Path(root) == project and "--no-optional-locks" in args
        return subprocess.CompletedProcess(args, 0, f"{recorded_at}\n\n{record}\n")

    monkeypatch.setattr(ucc.unity_lanes, "_git", history)
    os.utime(settings, (player_time + 10,) * 2)
    for rsp in (_responses(project)[0], _responses(project, "Assembly-CSharp-Editor")[0]):
        os.utime(rsp, (player_time + 30,) * 2)
    result = ucc.compile_check(str(project), runner=_ok_runner())
    assert result.verdict == "no_errors_found", result.reason

    recorded_at = player_time + 1
    _editor_only(project, "changed after its last Unity player compile")
    recorded_at = player_time - 100
    settings.write_bytes(original + b"  activeInputHandler: 2\n")
    os.utime(settings, (player_time + 10,) * 2)
    _editor_only(project, "changed after its last Unity player compile")
    settings.write_bytes(original)
    assert "editor" in _refuse(project)
