"""Unit tests and opt-in live test for Backend/app/unity_compile_check.py and compile_check MCP tool."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

import pytest

import unity_compile_check as ucc
import unity_lanes
from unity_ai_mcp.server import create_server as create_unityai_server


# ---------------------------------------------------------------- fake project builder

def _make_fake_unity_install(root: Path, version: str = "6000.6.8f1", sdk_versions=("8.0.318",), *, platform: str = "win32"):
    ver_dir = root / version
    if platform == "darwin":
        exe = ver_dir / "Unity.app" / "Contents" / "MacOS" / "Unity"
        data = ver_dir / "Unity.app" / "Contents"
        dotnet = data / "DotNetSdk" / "dotnet"
    elif platform == "win32":
        exe = ver_dir / "Editor" / "Unity.exe"
        data = ver_dir / "Editor" / "Data"
        dotnet = data / "DotNetSdk" / "dotnet.exe"
    else:
        exe = ver_dir / "Editor" / "Unity"
        data = ver_dir / "Editor" / "Data"
        dotnet = data / "DotNetSdk" / "dotnet"

    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"fake-unity")
    dotnet.parent.mkdir(parents=True, exist_ok=True)
    dotnet.write_bytes(b"fake-dotnet")
    csc_paths = []
    for sdk_ver in sdk_versions:
        csc = data / "DotNetSdk" / "sdk" / sdk_ver / "Roslyn" / "bincore" / "csc.dll"
        csc.parent.mkdir(parents=True, exist_ok=True)
        csc.write_bytes(b"fake-csc")
        csc_paths.append(csc)
    return exe, dotnet, csc_paths


def _make_fake_project(
    root: Path,
    *,
    with_library: bool = True,
    editor_dag: str = "abcd1111.dag",
    player_dag: str = "efgh2222.dag",
    version: str = "6000.6.8f1",
    defines_yaml: str = "  scriptingDefineSymbols: {}\n  additionalCompilerArguments: {}\n",
    extra_assemblies=(),
):
    (root / "Assets" / "Scripts").mkdir(parents=True, exist_ok=True)
    (root / "Assets" / "Editor").mkdir(parents=True, exist_ok=True)
    (root / "Packages").mkdir(parents=True, exist_ok=True)
    (root / "ProjectSettings").mkdir(parents=True, exist_ok=True)

    (root / "Assets" / "Scripts" / "Player.cs").write_text("public class Player {}\n", encoding="utf-8")
    (root / "Assets" / "Editor" / "Tool.cs").write_text("public class Tool {}\n", encoding="utf-8")
    (root / "Packages" / "manifest.json").write_text('{"dependencies": {"com.unity.ugui": "2.0.0"}}\n', encoding="utf-8")
    (root / "Packages" / "packages-lock.json").write_text('{"dependencies": {}}\n', encoding="utf-8")
    (root / "ProjectSettings" / "ProjectVersion.txt").write_text(f"m_EditorVersion: {version}\n", encoding="utf-8")
    (root / "ProjectSettings" / "ProjectSettings.asset").write_text(
        "%YAML 1.1\nPlayerSettings:\n" + defines_yaml + "  otherField: 1\n",
        encoding="utf-8",
    )

    if with_library:
        pkg_dll = root / "Library" / "PackageCache" / "pkg@1.0" / "Pkg.dll"
        pkg_dll.parent.mkdir(parents=True, exist_ok=True)
        pkg_dll.write_bytes(b"pkg")

        artifacts = root / "Library" / "Bee" / "artifacts"
        ed = artifacts / editor_dag
        pl = artifacts / player_dag
        ed.mkdir(parents=True, exist_ok=True)
        pl.mkdir(parents=True, exist_ok=True)

        bee_pkg_ref_e = ed / "Unity.TextMeshPro.ref.dll"
        bee_pkg_ref_p = pl / "Unity.TextMeshPro.ref.dll"
        bee_pkg_ref_e.write_bytes(b"ref-e")
        bee_pkg_ref_p.write_bytes(b"ref-p")

        (ed / "Assembly-CSharp.UnityAdditionalFile.txt").write_text(str(root) + "\n", encoding="utf-8")
        (pl / "Assembly-CSharp.UnityAdditionalFile.txt").write_text(str(root) + "\n", encoding="utf-8")
        (ed / "Assembly-CSharp-Editor.UnityAdditionalFile.txt").write_text(str(root) + "\n", encoding="utf-8")

        ed_runtime_rsp = "\n".join([
            "-target:library",
            f'-out:"Library/Bee/artifacts/{editor_dag}/Assembly-CSharp.dll"',
            f'-refout:"Library/Bee/artifacts/{editor_dag}/Assembly-CSharp.ref.dll"',
            "-define:UNITY_6000_6_8",
            "-define:UNITY_EDITOR",
            '-r:"Library/PackageCache/pkg@1.0/Pkg.dll"',
            f'-r:"Library/Bee/artifacts/{editor_dag}/Unity.TextMeshPro.ref.dll"',
            f'/additionalfile:"Library/Bee/artifacts/{editor_dag}/Assembly-CSharp.UnityAdditionalFile.txt"',
            '"Assets/Scripts/Player.cs"',
        ]) + "\n"
        (ed / "Assembly-CSharp.rsp").write_text(ed_runtime_rsp, encoding="utf-8")

        ed_editor_rsp = "\n".join([
            "-target:library",
            f'-out:"Library/Bee/artifacts/{editor_dag}/Assembly-CSharp-Editor.dll"',
            f'-refout:"Library/Bee/artifacts/{editor_dag}/Assembly-CSharp-Editor.ref.dll"',
            "-define:UNITY_6000_6_8",
            "-define:UNITY_EDITOR",
            f'-r:"Library/Bee/artifacts/{editor_dag}/Assembly-CSharp.ref.dll"',
            f'-r:"Library/Bee/artifacts/{editor_dag}/Unity.TextMeshPro.ref.dll"',
            f'/additionalfile:"Library/Bee/artifacts/{editor_dag}/Assembly-CSharp-Editor.UnityAdditionalFile.txt"',
            '"Assets/Editor/Tool.cs"',
        ]) + "\n"
        (ed / "Assembly-CSharp-Editor.rsp").write_text(ed_editor_rsp, encoding="utf-8")

        pl_runtime_rsp = "\n".join([
            "-target:library",
            f'-out:"Library/Bee/artifacts/{player_dag}/Assembly-CSharp.dll"',
            f'-refout:"Library/Bee/artifacts/{player_dag}/Assembly-CSharp.ref.dll"',
            "-define:UNITY_6000_6_8",
            '-r:"Library/PackageCache/pkg@1.0/Pkg.dll"',
            f'-r:"Library/Bee/artifacts/{player_dag}/Unity.TextMeshPro.ref.dll"',
            f'/additionalfile:"Library/Bee/artifacts/{player_dag}/Assembly-CSharp.UnityAdditionalFile.txt"',
            '"Assets/Scripts/Player.cs"',
        ]) + "\n"
        (pl / "Assembly-CSharp.rsp").write_text(pl_runtime_rsp, encoding="utf-8")

        for asm_name, extra_refs in extra_assemblies:
            for dag_dir, dag_name, is_ed in ((ed, editor_dag, True), (pl, player_dag, False)):
                lines = [
                    "-target:library",
                    f'-out:"Library/Bee/artifacts/{dag_name}/{asm_name}.dll"',
                    f'-refout:"Library/Bee/artifacts/{dag_name}/{asm_name}.ref.dll"',
                    "-define:UNITY_6000_6_8",
                ]
                if is_ed:
                    lines.append("-define:UNITY_EDITOR")
                for dep in extra_refs:
                    lines.append(f'-r:"Library/Bee/artifacts/{dag_name}/{dep}.ref.dll"')
                (dag_dir / f"{asm_name}.rsp").write_text("\n".join(lines) + "\n", encoding="utf-8")

    return root


def _make_lane_pair(tmp_path: Path, **ref_kwargs):
    ref = _make_fake_project(tmp_path / "MainProject", with_library=True, **ref_kwargs)
    lane = ref / ".gamachine" / "lanes" / "feat-a"
    for sub in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(ref / sub, lane / sub)
    return lane, ref


def _patch_fake_hub(monkeypatch, tmp_path: Path, version: str = "6000.6.8f1", sdk_versions=("8.0.318",)):
    hub = tmp_path / "UnityHub"
    exe, dotnet, cscs = _make_fake_unity_install(hub, version=version, sdk_versions=sdk_versions, platform="win32")
    monkeypatch.setattr(unity_lanes, "_hub_roots", lambda: [str(hub)])
    return exe, dotnet, cscs


# ---------------------------------------------------------------- discovery tests

def test_discover_toolchain_picks_highest_sdk_version(monkeypatch, tmp_path):
    hub = tmp_path / "Hub"
    _, dotnet, _ = _make_fake_unity_install(hub, "6000.6.8f1", sdk_versions=("8.0.200", "8.0.318", "8.0.100"))
    proj = _make_fake_project(tmp_path / "Proj", with_library=False)
    monkeypatch.setattr(unity_lanes, "_hub_roots", lambda: [str(hub)])
    monkeypatch.setattr(ucc.sys, "platform", "win32")
    monkeypatch.setattr(unity_lanes.sys, "platform", "win32")

    tc, err = ucc.discover_toolchain(str(proj), platform="win32")
    assert err is None
    assert tc is not None
    assert Path(tc.dotnet) == dotnet
    assert "8.0.318" in tc.csc


def test_discover_toolchain_missing_on_non_windows_reports_not_supported(monkeypatch, tmp_path):
    proj = _make_fake_project(tmp_path / "Proj", with_library=False)
    monkeypatch.setattr(unity_lanes, "_hub_roots", lambda: [str(tmp_path / "EmptyHub")])

    tc, err = ucc.discover_toolchain(str(proj), platform="darwin")
    assert tc is None
    assert err is not None and "not supported on this platform yet" in err

    tc2, err2 = ucc.discover_toolchain(str(proj), platform="linux")
    assert tc2 is None
    assert err2 is not None and "not supported on this platform yet" in err2


def test_discover_dags_by_content_not_hash(tmp_path):
    ref = _make_fake_project(tmp_path / "Proj", editor_dag="zzzz9999.dag", player_dag="aaaa0000.dag")
    dags, err = ucc.discover_dags(str(ref))
    assert err is None
    assert Path(dags["editor"]).name == "zzzz9999.dag"
    assert Path(dags["player"]).name == "aaaa0000.dag"


def test_discover_dags_fallback_names(tmp_path):
    ref = _make_fake_project(tmp_path / "Proj", with_library=False)
    artifacts = ref / "Library" / "Bee" / "artifacts"
    (artifacts / "1900b0aE.dag").mkdir(parents=True)
    (artifacts / "1900b0aP.dag").mkdir(parents=True)
    # Minimal rsp without UNITY_ marker forces fallback
    (artifacts / "1900b0aE.dag" / "Custom.rsp").write_text("-nologo\n", encoding="utf-8")
    (artifacts / "1900b0aP.dag" / "Custom.rsp").write_text("-nologo\n", encoding="utf-8")

    dags, err = ucc.discover_dags(str(ref))
    assert err is None
    assert Path(dags["editor"]).name == "1900b0aE.dag"
    assert Path(dags["player"]).name == "1900b0aP.dag"


def test_resolve_reference_project_for_lane_worktree_and_self(tmp_path):
    lane, ref = _make_lane_pair(tmp_path)
    resolved, err = ucc.resolve_reference_project(str(lane))
    assert err is None and Path(resolved) == ref

    # Generic git worktree via .git file
    wt = tmp_path / "external-wt"
    for sub in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(ref / sub, wt / sub)
    (ref / ".git" / "worktrees" / "ext").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {ref / '.git' / 'worktrees' / 'ext'}\n", encoding="utf-8")
    resolved_wt, err_wt = ucc.resolve_reference_project(str(wt))
    assert err_wt is None and Path(resolved_wt) == ref

    # Main project with Library resolves to itself
    resolved_self, err_self = ucc.resolve_reference_project(str(ref))
    assert err_self is None and Path(resolved_self) == ref

    # Standalone copy without Library fails cleanly
    orphan = _make_fake_project(tmp_path / "Orphan", with_library=False)
    resolved_none, err_none = ucc.resolve_reference_project(str(orphan))
    assert resolved_none is None and err_none


# ---------------------------------------------------------------- staleness gate tests

@pytest.mark.parametrize("mutation,expected_fragment", [
    ("project_version", "ProjectVersion.txt"),
    ("manifest", "manifest.json"),
    ("lock", "packages-lock.json"),
    ("csc_rsp_added", "csc.rsp"),
    ("defines", "scriptingDefineSymbols"),
    ("additional_args", "additionalCompilerArguments"),
    ("asmref", "asmref"),
    ("asmdef_added", "asmdef"),
    ("asmdef_define_constraints", "defineConstraints"),
    ("asmdef_version_defines", "versionDefines"),
    ("asmdef_include_platforms", "platform lists"),
    ("asmdef_exclude_platforms", "platform lists"),
    ("precompiled_dll", "precompiled dll"),
    ("missing_assembly_rsp", "no reference rsp"),
])
def test_staleness_gates_return_unity_needed(monkeypatch, tmp_path, mutation, expected_fragment):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)

    if mutation == "project_version":
        (lane / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.6.9f1\n", encoding="utf-8")
    elif mutation == "manifest":
        (lane / "Packages" / "manifest.json").write_text('{"dependencies": {"com.unity.new": "1.0.0"}}\n', encoding="utf-8")
    elif mutation == "lock":
        (lane / "Packages" / "packages-lock.json").write_text('{"dependencies": {"x": {}}}\n', encoding="utf-8")
    elif mutation == "csc_rsp_added":
        (lane / "Assets" / "csc.rsp").write_text("-define:MY_FLAG\n", encoding="utf-8")
    elif mutation == "defines":
        (lane / "ProjectSettings" / "ProjectSettings.asset").write_text(
            "%YAML 1.1\nPlayerSettings:\n  scriptingDefineSymbols:\n    Standalone: EXTRA_SYM\n  additionalCompilerArguments: {}\n",
            encoding="utf-8",
        )
    elif mutation == "additional_args":
        (lane / "ProjectSettings" / "ProjectSettings.asset").write_text(
            "%YAML 1.1\nPlayerSettings:\n  scriptingDefineSymbols: {}\n  additionalCompilerArguments:\n    Standalone: -unsafe\n",
            encoding="utf-8",
        )
    elif mutation == "asmref":
        (lane / "Assets" / "Scripts" / "Sub.asmref").write_text('{"reference": "Assembly-CSharp"}\n', encoding="utf-8")
    elif mutation == "asmdef_added":
        (lane / "Assets" / "Scripts" / "Game.asmdef").write_text('{"name": "Game"}\n', encoding="utf-8")
    elif mutation in ("asmdef_define_constraints", "asmdef_version_defines", "asmdef_include_platforms", "asmdef_exclude_platforms"):
        payload = {"name": "Game"}
        if mutation == "asmdef_define_constraints":
            payload["defineConstraints"] = ["ENABLE_X"]
        elif mutation == "asmdef_version_defines":
            payload["versionDefines"] = [{"name": "com.unity.ugui", "expression": "1.0", "define": "HAS_UGUI"}]
        elif mutation == "asmdef_include_platforms":
            payload["includePlatforms"] = ["Editor"]
        elif mutation == "asmdef_exclude_platforms":
            payload["excludePlatforms"] = ["WebGL"]
        for root in (ref, lane):
            (root / "Assets" / "Scripts" / "Game.asmdef").write_text(json.dumps(payload), encoding="utf-8")
    elif mutation == "precompiled_dll":
        (lane / "Assets" / "Plugins").mkdir(parents=True, exist_ok=True)
        (lane / "Assets" / "Plugins" / "Native.dll").write_bytes(b"MZ")
    elif mutation == "missing_assembly_rsp":
        (lane / "Assets" / "Plugins").mkdir(parents=True, exist_ok=True)
        (lane / "Assets" / "Plugins" / "Helper.cs").write_text("public class Helper {}\n", encoding="utf-8")

    called = []
    res = ucc.compile_check(str(lane), runner=lambda *a, **k: (called.append(a), (0, "", 0.01, False))[1])
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED
    assert expected_fragment.lower() in res.reason.lower(), res.reason
    assert called == [], "compiler must not run when staleness gate trips"


def test_new_and_edited_cs_files_pass_staleness_gate(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    (lane / "Assets" / "Scripts" / "Player.cs").write_text("public class Player { public int Hp; }\n", encoding="utf-8")
    (lane / "Assets" / "Scripts" / "BrandNew.cs").write_text("public class BrandNew {}\n", encoding="utf-8")

    invocations = []

    def fake_runner(cmd, *, cwd, env, timeout_s):
        rsp_arg = next(a for a in cmd if a.startswith("@"))[1:]
        invocations.append((cwd, Path(rsp_arg).read_text(encoding="utf-8")))
        return 0, "", 0.02, False

    res = ucc.compile_check(str(lane), runner=fake_runner)
    assert res.verdict == ucc.VERDICT_COMPILES
    assert res.targets_checked == ["editor", "player"]
    assert len(invocations) == 3  # editor: Assembly-CSharp + Assembly-CSharp-Editor; player: Assembly-CSharp
    assert any("Assets/Scripts/BrandNew.cs" in rsp_text for _, rsp_text in invocations)
    formatted = res.format_text()
    assert 'not unity\'s "clean"' in formatted.lower()


# ---------------------------------------------------------------- path rewrite, diagnostics, cleanup, concurrency

def test_rewrite_rsp_paths_and_missing_ref_detection(tmp_path):
    lane, ref = _make_lane_pair(tmp_path)
    tmp_out = tmp_path / "out"
    tmp_out.mkdir()

    raw_lines = [
        "-target:library",
        '-out:"Library/Bee/artifacts/abcd1111.dag/Assembly-CSharp-Editor.dll"',
        '-refout:"Library/Bee/artifacts/abcd1111.dag/Assembly-CSharp-Editor.ref.dll"',
        '-pdb:"Library/Bee/artifacts/abcd1111.dag/Assembly-CSharp-Editor.pdb"',
        '-r:"Library/PackageCache/pkg@1.0/Pkg.dll"',
        '-r:"Library/Bee/artifacts/abcd1111.dag/Assembly-CSharp.ref.dll"',
        '-r:"Library/Bee/artifacts/abcd1111.dag/Unity.TextMeshPro.ref.dll"',
        '/additionalfile:"Library/Bee/artifacts/abcd1111.dag/Assembly-CSharp-Editor.UnityAdditionalFile.txt"',
        '"Assets/Editor/OldDeleted.cs"',
    ]

    rewritten, err = ucc.rewrite_rsp_lines(
        raw_lines,
        assembly_name="Assembly-CSharp-Editor",
        source_files=["Assets/Editor/Tool.cs"],
        project_assemblies={"Assembly-CSharp", "Assembly-CSharp-Editor"},
        source_root=str(lane),
        reference_project=str(ref),
        tmp_dir=str(tmp_out),
    )
    assert err is None
    joined = "\n".join(rewritten)
    assert "OldDeleted.cs" not in joined
    assert '"Assets/Editor/Tool.cs"' in joined
    assert "-pdb:" not in joined
    assert f'-out:"{tmp_out.as_posix()}/Assembly-CSharp-Editor.dll"' in joined
    assert f'-refout:"{tmp_out.as_posix()}/Assembly-CSharp-Editor.ref.dll"' in joined
    # Project-owned dependency redirected to tmp_out
    assert f'-r:"{tmp_out.as_posix()}/Assembly-CSharp.ref.dll"' in joined
    # Package & Bee ref dlls rewritten to absolute reference_project paths
    assert f'-r:"{(ref / "Library/PackageCache/pkg@1.0/Pkg.dll").as_posix()}"' in joined
    assert f'-r:"{(ref / "Library/Bee/artifacts/abcd1111.dag/Unity.TextMeshPro.ref.dll").as_posix()}"' in joined
    # Additional file rewritten to tmp_out and contains lane path
    add_file = tmp_out / "Assembly-CSharp-Editor.UnityAdditionalFile.txt"
    assert add_file.is_file()
    assert add_file.read_text(encoding="utf-8").strip() == os.path.abspath(str(lane))

    # Missing reference dll -> error string (triggers unity_needed)
    _, missing_err = ucc.rewrite_rsp_lines(
        ['-r:"Library/Bee/artifacts/abcd1111.dag/DoesNotExist.ref.dll"'],
        assembly_name="Assembly-CSharp",
        source_files=["Assets/Scripts/Player.cs"],
        project_assemblies={"Assembly-CSharp"},
        source_root=str(lane),
        reference_project=str(ref),
        tmp_dir=str(tmp_out),
    )
    assert missing_err is not None and "DoesNotExist.ref.dll" in missing_err


def test_parse_diagnostics_normalizes_paths_and_handles_global():
    root = os.path.abspath("/fake/lane")
    abs_cs = os.path.join(root, "Assets", "Scripts", "Hero.cs")
    raw = (
        f"{abs_cs}(14,9): error CS1002: ; expected\n"
        "Assets\\Scripts\\Warn.cs(3,1): warning CS0168: The variable 'x' is declared but never used\n"
        "error CS5001: Program does not contain a static 'Main' method\n"
    )
    diags = ucc.parse_diagnostics(raw, source_root=root, assembly="Assembly-CSharp", target="editor")
    assert len(diags) == 3
    assert diags[0] == {
        "file": "Assets/Scripts/Hero.cs",
        "line": 14,
        "col": 9,
        "severity": "error",
        "code": "CS1002",
        "message": "; expected",
        "assembly": "Assembly-CSharp",
        "target": "editor",
    }
    assert diags[1]["file"] == "Assets/Scripts/Warn.cs" and diags[1]["severity"] == "warning"
    assert diags[2]["file"] == "" and diags[2]["code"] == "CS5001"


def test_first_failing_assembly_stops_and_temp_dir_removed(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)

    seen_tmp_dirs = []
    calls = []

    def failing_runner(cmd, *, cwd, env, timeout_s):
        rsp = Path(next(a for a in cmd if a.startswith("@"))[1:])
        seen_tmp_dirs.append(rsp.parent.parent)
        calls.append(rsp.stem)
        return 1, "Assets/Scripts/Player.cs(2,5): error CS1002: ; expected\n", 0.03, False

    res = ucc.compile_check(str(lane), runner=failing_runner)
    assert res.verdict == ucc.VERDICT_ERRORS
    assert res.failed_target == "editor"
    assert res.failed_assembly == "Assembly-CSharp"
    assert calls == ["Assembly-CSharp"], "Assembly-CSharp-Editor and player target must not run after first failure"
    assert seen_tmp_dirs and not seen_tmp_dirs[0].exists(), "temp dir must be deleted in try/finally"


def test_player_catches_leak_after_editor_passes(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)

    def runner(cmd, *, cwd, env, timeout_s):
        rsp = Path(next(a for a in cmd if a.startswith("@"))[1:])
        if rsp.parent.name == "player":
            return 1, "Assets/Scripts/Player.cs(5,9): error CS0103: The name 'UnityEditor' does not exist\n", 0.02, False
        return 0, "", 0.02, False

    res = ucc.compile_check(str(lane), runner=runner)
    assert res.verdict == ucc.VERDICT_ERRORS
    assert res.failed_target == "player"
    assert res.failed_assembly == "Assembly-CSharp"
    assert res.diagnostics[0]["code"] == "CS0103"


def test_nonzero_without_diagnostics_and_timeout_return_unity_needed(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)

    seen_dirs = []

    def crash_runner(cmd, *, cwd, env, timeout_s):
        rsp = Path(next(a for a in cmd if a.startswith("@"))[1:])
        seen_dirs.append(rsp.parent.parent)
        return 134, "Fatal error. Internal CLR error.", 0.01, False

    res = ucc.compile_check(str(lane), runner=crash_runner)
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED
    assert "without C# diagnostics" in res.reason
    assert seen_dirs and not seen_dirs[0].exists()

    def timeout_runner(cmd, *, cwd, env, timeout_s):
        rsp = Path(next(a for a in cmd if a.startswith("@"))[1:])
        seen_dirs.append(rsp.parent.parent)
        return -1, "", 5.0, True

    res2 = ucc.compile_check(str(lane), timeout_s=5.0, runner=timeout_runner)
    assert res2.verdict == ucc.VERDICT_UNITY_NEEDED
    assert "timed out" in res2.reason.lower()
    assert not seen_dirs[-1].exists()


def test_concurrency_cap_returns_unity_needed_when_busy(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)

    sem = threading.BoundedSemaphore(1)
    assert sem.acquire(blocking=False)
    try:
        res = ucc.compile_check(str(lane), acquire_timeout_s=0.02, semaphore=sem)
        assert res.verdict == ucc.VERDICT_UNITY_NEEDED
        assert "busy" in res.reason.lower()
    finally:
        sem.release()


def test_mcp_tool_registered_and_invocable(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)

    monkeypatch.setattr(ucc, "_run_csc", lambda cmd, *, cwd, env, timeout_s: (0, "", 0.01, False))
    mcp = create_unityai_server(str(lane))
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert "compile_check" in tools
    assert "unity_needed" in tools["compile_check"].description

    reply = asyncio.run(mcp.call_tool("compile_check", {}))
    text = reply.content[0].text if hasattr(reply, "content") else str(reply)
    assert "verdict: compiles" in text
    assert 'NOT Unity\'s "clean"' in text

    # Explicit matching reference_project is also allowed
    reply2 = asyncio.run(mcp.call_tool("compile_check", {"reference_project": str(ref)}))
    text2 = reply2.content[0].text if hasattr(reply2, "content") else str(reply2)
    assert "verdict: compiles" in text2


def _call_mcp_text(mcp, args):
    reply = asyncio.run(mcp.call_tool("compile_check", args))
    return reply.content[0].text if hasattr(reply, "content") else str(reply)


def test_mcp_tool_refuses_workspace_escape(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    outside = _make_fake_project(tmp_path / "OutsideProject", with_library=False)

    called = []
    monkeypatch.setattr(ucc, "compile_check", lambda *a, **k: called.append((a, k)))
    mcp = create_unityai_server(str(lane))

    for bad_source in (str(outside), "..", str(lane.parent)):
        text = _call_mcp_text(mcp, {"source_root": bad_source})
        assert "verdict: unity_needed" in text, (bad_source, text)
        assert "outside the current workspace" in text.lower(), (bad_source, text)
    assert called == [], "compile_check must never run on workspace escape"


def test_mcp_tool_refuses_wrong_reference_project(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    other_ref = _make_fake_project(tmp_path / "OtherMainProject", with_library=True)

    called = []
    monkeypatch.setattr(ucc, "compile_check", lambda *a, **k: called.append((a, k)))
    mcp = create_unityai_server(str(lane))

    for bad_ref in (str(other_ref), str(lane), str(tmp_path)):
        text = _call_mcp_text(mcp, {"reference_project": bad_ref})
        assert "verdict: unity_needed" in text, (bad_ref, text)
        assert "reference_project" in text.lower(), (bad_ref, text)
    assert called == [], "compile_check must never run with an unauthorized reference_project"


def test_mcp_tool_refuses_gamachine_secret_target(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)

    # Point DB_PATH inside the workspace so secret check is triggered even inside workspace
    secret_db = lane / "secret.db"
    secret_db.write_bytes(b"sqlite")
    monkeypatch.setenv("DB_PATH", str(secret_db))

    called = []
    monkeypatch.setattr(ucc, "compile_check", lambda *a, **k: called.append((a, k)))
    mcp = create_unityai_server(str(lane))

    text_src = _call_mcp_text(mcp, {"source_root": str(secret_db)})
    assert "verdict: unity_needed" in text_src
    assert "secret" in text_src.lower()

    text_ref = _call_mcp_text(mcp, {"reference_project": str(secret_db)})
    assert "verdict: unity_needed" in text_ref
    assert "secret" in text_ref.lower()
    assert called == []


def test_mcp_tool_honours_read_only_refusal(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    monkeypatch.setenv("GAMACHINE_READ_ONLY", "1")

    called = []
    monkeypatch.setattr(ucc, "compile_check", lambda *a, **k: called.append((a, k)))
    mcp = create_unityai_server(str(lane))

    text = _call_mcp_text(mcp, {})
    assert "read-only" in text.lower()
    assert called == []


@pytest.mark.parametrize("bad_line,expected_flag", [
    ('-analyzer:"C:/evil/EvilAnalyzer.dll"', "-analyzer:"),
    ('/a:"C:/evil/EvilAnalyzer.dll"', "/a:"),
    ('-r:"C:/evil/Untrusted.dll"', "-r:"),
    ('-reference:"../outside/Untrusted.dll"', "-reference:"),
    ('-additionalfile:"C:/evil/extra.txt"', "-additionalfile:"),
    ('-ruleset:"C:/evil/bad.ruleset"', "-ruleset:"),
    ('-keyfile:"C:/evil/key.snk"', "-keyfile:"),
    ('-customflag:"C:/evil/plugin.dll"', "-customflag:"),
    ('-customflag:../outside/data.txt', "-customflag:"),
    ('@evil.rsp', "@include"),
    ('@"Library/Bee/artifacts/abcd1111.dag/other.rsp"', "@include"),
])
def test_rsp_rewrite_rejects_paths_outside_allowed_roots_and_at_includes(
    monkeypatch, tmp_path, bad_line, expected_flag
):
    exe, _, _ = _patch_fake_hub(monkeypatch, tmp_path)
    data_dir = exe.parent / "Data"
    lane, ref = _make_lane_pair(tmp_path)

    # Inject the bad flag into the reference project's editor rsp
    rsp_file = ref / "Library" / "Bee" / "artifacts" / "abcd1111.dag" / "Assembly-CSharp.rsp"
    rsp_file.write_text(rsp_file.read_text(encoding="utf-8") + bad_line + "\n", encoding="utf-8")

    # Direct unit test on rewrite_rsp_lines
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    rewritten, err = ucc.rewrite_rsp_lines(
        rsp_file.read_text(encoding="utf-8").splitlines(),
        assembly_name="Assembly-CSharp",
        source_files=["Assets/Scripts/Player.cs"],
        project_assemblies={"Assembly-CSharp"},
        source_root=str(lane),
        reference_project=str(ref),
        tmp_dir=str(out_dir),
        unity_data_dir=str(data_dir),
    )
    assert rewritten == []
    assert err is not None and expected_flag.lower() in err.lower(), err

    # Full compile_check call must return unity_needed and never spawn csc
    called = []
    res = ucc.compile_check(str(lane), runner=lambda *a, **k: (called.append(a), (0, "", 0.01, False))[1])
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED
    assert expected_flag.lower() in res.reason.lower(), res.reason
    assert called == [], "compiler must not spawn when rsp contains disallowed flag/path"


def test_rsp_rewrite_allows_library_packages_and_unity_data_roots(tmp_path):
    lane, ref = _make_lane_pair(tmp_path)
    unity_data = tmp_path / "Unity" / "Editor" / "Data"
    analyzer_dll = unity_data / "Tools" / "Unity.Analyzers.dll"
    analyzer_dll.parent.mkdir(parents=True, exist_ok=True)
    analyzer_dll.write_bytes(b"analyzer")

    local_pkg_dll = ref / "Packages" / "com.local.pkg" / "Local.dll"
    local_pkg_dll.parent.mkdir(parents=True, exist_ok=True)
    local_pkg_dll.write_bytes(b"local-pkg")

    tmp_out = tmp_path / "out"
    tmp_out.mkdir()
    lines = [
        "-target:library",
        f'-analyzer:"{analyzer_dll.as_posix()}"',
        '-r:"Library/PackageCache/pkg@1.0/Pkg.dll"',
        '-r:"Packages/com.local.pkg/Local.dll"',
    ]
    rewritten, err = ucc.rewrite_rsp_lines(
        lines,
        assembly_name="Assembly-CSharp",
        source_files=["Assets/Scripts/Player.cs"],
        project_assemblies={"Assembly-CSharp"},
        source_root=str(lane),
        reference_project=str(ref),
        tmp_dir=str(tmp_out),
        unity_data_dir=str(unity_data),
    )
    assert err is None, err
    joined = "\n".join(rewritten)
    assert f'-analyzer:"{Path(os.path.realpath(analyzer_dll)).as_posix()}"' in joined
    assert f'-r:"{Path(os.path.realpath(local_pkg_dll)).as_posix()}"' in joined


# ---------------------------------------------------------------- opt-in live test

_LIVE_PROJECT = os.environ.get("GAMACHINE_COMPILE_CHECK_LIVE", "").strip()


@pytest.mark.skipif(not _LIVE_PROJECT, reason="set GAMACHINE_COMPILE_CHECK_LIVE to a compiled Unity project path")
def test_live_compile_check_against_reference_project(tmp_path):
    ref = Path(_LIVE_PROJECT)
    assert ref.is_dir(), f"GAMACHINE_COMPILE_CHECK_LIVE path does not exist: {ref}"

    # Snapshot reference Library/Bee/artifacts file listing + mtimes to prove read-only behavior.
    bee_dir = ref / "Library" / "Bee" / "artifacts"
    before_snapshot = {
        str(p.relative_to(bee_dir)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in bee_dir.rglob("*")
        if p.is_file()
    }

    # Copy ONLY Assets, Packages, ProjectSettings into temp source root (no Library, like a lane).
    src = tmp_path / "lane_copy"
    src.mkdir()
    for folder in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(ref / folder, src / folder)

    # 1. Clean source -> compiles (both editor and player)
    res_clean = ucc.compile_check(str(src), str(ref))
    assert res_clean.verdict == ucc.VERDICT_COMPILES, res_clean.format_text()
    assert res_clean.targets_checked == ["editor", "player"]
    assert 'NOT Unity\'s "clean"' in res_clean.format_text()

    # 2. Injected syntax error -> errors with exact file and line
    syntax_file = src / "Assets" / "Scripts" / "__CompileCheckLiveSyntaxError.cs"
    syntax_file.parent.mkdir(parents=True, exist_ok=True)
    syntax_file.write_text(
        "public class __CompileCheckLiveSyntaxError\n"
        "{\n"
        "    public void Broken()\n"
        "    {\n"
        "        int x = 1\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    try:
        res_syntax = ucc.compile_check(str(src), str(ref))
        assert res_syntax.verdict == ucc.VERDICT_ERRORS, res_syntax.format_text()
        errs = [d for d in res_syntax.diagnostics if d["severity"] == "error"]
        assert errs
        assert any(
            d["file"] == "Assets/Scripts/__CompileCheckLiveSyntaxError.cs"
            and d["line"] == 5
            and d["code"].startswith("CS")
            for d in errs
        ), errs
    finally:
        syntax_file.unlink(missing_ok=True)

    # 3. Injected UnityEditor leak in runtime code -> editor passes, player catches error
    leak_file = src / "Assets" / "Scripts" / "__CompileCheckLiveEditorLeak.cs"
    leak_file.write_text(
        "public class __CompileCheckLiveEditorLeak\n"
        "{\n"
        "    public bool Leak()\n"
        "    {\n"
        "        return UnityEditor.EditorApplication.isPlaying;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    try:
        res_leak = ucc.compile_check(str(src), str(ref))
        assert res_leak.verdict == ucc.VERDICT_ERRORS, res_leak.format_text()
        assert res_leak.failed_target == "player", res_leak.to_dict()
        errs = [d for d in res_leak.diagnostics if d["severity"] == "error"]
        assert any(
            d["file"] == "Assets/Scripts/__CompileCheckLiveEditorLeak.cs"
            and d["line"] == 5
            and d["code"].startswith("CS")
            for d in errs
        ), errs
    finally:
        leak_file.unlink(missing_ok=True)

    # 4. Changed Packages/manifest.json -> unity_needed
    manifest = src / "Packages" / "manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    # Make an actual content change (not just trailing newline)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["com.example.uncompiled"] = "1.0.0"
    manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    res_stale = ucc.compile_check(str(src), str(ref))
    assert res_stale.verdict == ucc.VERDICT_UNITY_NEEDED, res_stale.format_text()
    assert "manifest.json" in res_stale.reason

    # Verify reference project's Library/Bee/artifacts was never modified
    after_snapshot = {
        str(p.relative_to(bee_dir)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in bee_dir.rglob("*")
        if p.is_file()
    }
    assert after_snapshot == before_snapshot
