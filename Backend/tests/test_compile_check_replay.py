"""Regression cases for replaying a Unity build without starting the editor."""

import os
import stat
import time
from pathlib import Path

import pytest

import unity_compile_check as ucc
from test_unity_compile_check import (
    _backdate, _make_dir_link, _make_fake_project, _make_lane_pair, _ok_runner, _patch_fake_hub,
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


@pytest.mark.parametrize("setting", [
    "activeInputHandler: 2", "apiCompatibilityLevel: 3",
    "additionalCompilerArguments:\n    Standalone: -warnaserror+", "futureCompilerOption: 1",
])
def test_settings_changed_since_only_player_build(project, setting):
    settings = project / "ProjectSettings/ProjectSettings.asset"
    settings.write_text("PlayerSettings:\n  " + setting + "\n")
    os.utime(_responses(project)[0], None)
    assert "player" in _refuse(project)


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
    _refuse(project)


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
        link.rmdir() if os.name == "nt" else link.unlink()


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
        file = Path(kwargs["env"]["DOTNET_CLI_HOME"]) / "cache"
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
