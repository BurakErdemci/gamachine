"""Unit tests and opt-in live test for Backend/app/unity_compile_check.py and compile_check MCP tool."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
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
    exe, dotnet, cscs = _make_fake_unity_install(hub, version=version, sdk_versions=sdk_versions, platform=sys.platform)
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

    # A .git file inside the workspace never redirects the reference (the workspace can write it)
    wt = tmp_path / "external-wt"
    for sub in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(ref / sub, wt / sub)
    (ref / ".git" / "worktrees" / "ext").mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {ref / '.git' / 'worktrees' / 'ext'}\n", encoding="utf-8")
    resolved_wt, err_wt = ucc.resolve_reference_project(str(wt))
    assert resolved_wt is None and err_wt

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
    ("defines", "ProjectSettings.asset"),
    ("additional_args", "ProjectSettings.asset"),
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
            # Exactly ["Editor"] is modelled (editor-only assembly); any other list is not
            payload["includePlatforms"] = ["Editor", "WindowsStandalone64"]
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
    assert res.verdict == ucc.VERDICT_NO_ERRORS
    assert res.targets_checked == ["editor", "player"]
    assert len(invocations) == 3  # editor: Assembly-CSharp + Assembly-CSharp-Editor; player: Assembly-CSharp
    assert any("Assets/Scripts/BrandNew.cs" in rsp_text for _, rsp_text in invocations)
    formatted = res.format_text()
    assert 'before tests or merge' in formatted.lower()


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
    assert "verdict: no_errors_found" in text
    assert 'before tests or merge' in text.lower()

    # Explicit matching reference_project is also allowed
    reply2 = asyncio.run(mcp.call_tool("compile_check", {"reference_project": str(ref)}))
    text2 = reply2.content[0].text if hasattr(reply2, "content") else str(reply2)
    assert "verdict: no_errors_found" in text2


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


# ---------------------------------------------------------------- audit fix round (2026-12-15)

def _ok_runner(calls=None):
    def runner(cmd, *, cwd, env, timeout_s):
        if calls is not None:
            rsp = Path(next(a for a in cmd if a.startswith("@"))[1:])
            calls.append((rsp.parent.name, rsp.stem, rsp.read_text(encoding="utf-8")))
        return 0, "", 0.01, False
    return runner


def _add_embedded_package(root: Path):
    pkg = root / "Packages" / "com.example.embedded"
    (pkg / "Runtime").mkdir(parents=True, exist_ok=True)
    (pkg / "package.json").write_text('{"name": "com.example.embedded", "version": "1.0.0"}\n', encoding="utf-8")
    (pkg / "Runtime" / "Api.cs").write_text("namespace Ex { public class Api {} }\n", encoding="utf-8")
    return pkg


def _backdate(root: Path, seconds: float = 3600.0):
    when = time.time() - seconds
    for p in root.rglob("*"):
        if p.is_file():
            os.utime(p, (when, when))


def _make_dir_link(link: Path, target: Path) -> bool:
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


@pytest.mark.parametrize("mutation,expected_fragment", [
    ("unsafe", "ProjectSettings.asset"),
    ("input_handler", "ProjectSettings.asset"),
    ("api_level", "ProjectSettings.asset"),
    ("embedded_edit", "com.example.embedded/Runtime/Api.cs"),
    ("embedded_new_file", "com.example.embedded/Runtime/New.cs"),
])
def test_scripting_settings_and_embedded_packages_gate(monkeypatch, tmp_path, mutation, expected_fragment):
    _patch_fake_hub(monkeypatch, tmp_path)
    ref = _make_fake_project(
        tmp_path / "MainProject",
        defines_yaml="  scriptingDefineSymbols: {}\n  additionalCompilerArguments: {}\n"
        "  allowUnsafeCode: 0\n  activeInputHandler: 1\n  apiCompatibilityLevel: 6\n",
    )
    _add_embedded_package(ref)
    lane = ref / ".gamachine" / "lanes" / "feat-a"
    for sub in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(ref / sub, lane / sub)
    settings = lane / "ProjectSettings" / "ProjectSettings.asset"
    pkg = lane / "Packages" / "com.example.embedded" / "Runtime"
    if mutation == "unsafe":
        settings.write_text(settings.read_text(encoding="utf-8").replace("allowUnsafeCode: 0", "allowUnsafeCode: 1"), encoding="utf-8")
    elif mutation == "input_handler":
        settings.write_text(settings.read_text(encoding="utf-8").replace("activeInputHandler: 1", "activeInputHandler: 0"), encoding="utf-8")
    elif mutation == "api_level":
        settings.write_text(settings.read_text(encoding="utf-8").replace("apiCompatibilityLevel: 6", "apiCompatibilityLevel: 3"), encoding="utf-8")
    elif mutation == "embedded_edit":
        (pkg / "Api.cs").write_text("this is not C# {{{\n", encoding="utf-8")
    elif mutation == "embedded_new_file":
        (pkg / "New.cs").write_text("namespace Ex { public class New {} }\n", encoding="utf-8")

    calls = []
    res = ucc.compile_check(str(lane), runner=_ok_runner(calls))
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED, res.format_text()
    assert expected_fragment.lower() in res.reason.lower(), res.reason
    assert calls == []


def test_package_checkout_eol_only_for_text(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    for root, eol in ((ref, b"\r\n"), (lane, b"\n")):
        pkg = _add_embedded_package(root)
        (pkg / "Runtime/Api.cs").write_bytes(b"class Api {}" + eol)
        (pkg / "package.json").write_bytes(b"{}" + eol)
        (pkg / "Plugin.dll").write_bytes(b"MZ\r\n")
    _backdate(ref)
    result = ucc.compile_check(str(lane), runner=_ok_runner())
    assert result.verdict == "no_errors_found", result.format_text()
    (pkg / "Plugin.dll").write_bytes(b"MZ\n")
    assert "Plugin.dll" in ucc.compile_check(str(lane), runner=_ok_runner()).reason


@pytest.mark.parametrize("option", ["-unsafe+", "-define:FOO"])
def test_player_must_reflect_scripting_options(monkeypatch, tmp_path, option):
    _patch_fake_hub(monkeypatch, tmp_path)
    settings = "  allowUnsafeCode: 1\n" if option == "-unsafe+" else "  scriptingDefineSymbols:\n    Standalone: FOO\n"
    lane, ref = _make_lane_pair(tmp_path, defines_yaml=settings)
    for dag in ("abcd1111.dag", "efgh2222.dag"):
        rsp = ref / "Library/Bee/artifacts" / dag / "Assembly-CSharp.rsp"
        with rsp.open("a") as stream:
            stream.write(option + "\n")
        if dag == "abcd1111.dag" and option.startswith("-define"):
            with (rsp.parent / "Assembly-CSharp-Editor.rsp").open("a") as stream:
                stream.write(option + "\n")
        result = ucc.compile_check(str(lane), runner=_ok_runner())
        assert result.verdict == "no_errors_found", result.format_text()
        if dag == "abcd1111.dag":
            assert result.targets_checked == ["editor"]
            assert "player target was skipped" in result.note
            expected = "allowUnsafeCode" if option == "-unsafe+" else "missing defines: FOO"
            assert expected in result.note
            assert "UnityEditor calls in runtime code" in result.note
        else:
            assert result.targets_checked == ["editor", "player"]


@pytest.mark.parametrize(("cache", "reason"), [
    ("missing", "no player Bee response files"),
    ("other platform", "platforms do not match"),
    ("missing reference", "missing reference assembly"),
])
def test_unusable_player_cache_returns_editor_verdict(monkeypatch, tmp_path, cache, reason):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    rsp = ref / "Library/Bee/artifacts/efgh2222.dag/Assembly-CSharp.rsp"
    if cache == "missing":
        rsp.unlink()
    else:
        line = ('-define:UNITY_ANDROID' if cache == "other platform"
                else '-r:"Library/Bee/artifacts/efgh2222.dag/Missing.ref.dll"')
        with rsp.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    calls = []
    result = ucc.compile_check(str(lane), runner=_ok_runner(calls))
    assert result.verdict == "no_errors_found", result.format_text()
    assert result.targets_checked == ["editor"]
    assert len(calls) == 2
    assert reason in result.note and "UnityEditor calls in runtime code" in result.note


@pytest.mark.parametrize(("missing", "reason"), [
    ("response", "no player Bee response files"),
    ("reference", "missing reference assembly"),
])
def test_editor_errors_show_missing_player_note_in_tool_text(monkeypatch, tmp_path, missing, reason):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    rsp = ref / "Library/Bee/artifacts/efgh2222.dag/Assembly-CSharp.rsp"
    if missing == "response":
        rsp.unlink()
    else:
        with rsp.open("a", encoding="utf-8") as stream:
            stream.write('-r:"Library/Bee/artifacts/efgh2222.dag/Missing.ref.dll"\n')
    output = "Assets/Scripts/Player.cs(1,1): error CS1002: ; expected"
    monkeypatch.setattr(ucc, "_run_csc", lambda *args, **kwargs: (1, output, 0.01, False))

    result = ucc.compile_check(str(lane))
    assert result.verdict == "errors" and result.targets_checked == ["editor"]
    assert reason in result.note
    text = _call_mcp_text(create_unityai_server(str(lane)), {})
    assert "verdict: errors (target: editor" in text and "error CS1002" in text
    assert result.note in text and "UnityEditor calls in runtime code" in text


def test_self_settings_save_invalidates_cache(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    proj = _make_fake_project(tmp_path / "Main")
    _backdate(proj)
    with (proj / "ProjectSettings/ProjectSettings.asset").open("a") as stream:
        stream.write("  companyName: Another\n")
    result = ucc.compile_check(str(proj), runner=_ok_runner())
    assert result.verdict == "unity_needed" and "ProjectSettings.asset" in result.reason


@pytest.mark.parametrize("name", ["Assembly-CSharp-firstpass", "Core"])
def test_cached_reference_cannot_replace_deleted_assembly(monkeypatch, tmp_path, name):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path, extra_assemblies=[(name, [])])
    for root in (ref, lane):
        plugins = root / "Assets/Plugins"
        plugins.mkdir()
        if name == "Core":
            (plugins / "Core.asmdef").write_text('{"name":"Core"}')
    (ref / "Assets/Plugins/Last.cs").write_text("class Last {}")
    for dag in ("abcd1111.dag", "efgh2222.dag"):
        path = ref / "Library/Bee/artifacts" / dag
        (path / f"{name}.ref.dll").write_bytes(b"old")
        with (path / "Assembly-CSharp.rsp").open("a") as stream:
            stream.write(f'-r:"Library/Bee/artifacts/{dag}/{name}.ref.dll"\n')
    result = ucc.compile_check(str(lane), runner=_ok_runner())
    assert result.verdict == "unity_needed" and name in result.reason


def test_unknown_project_settings_change_requires_unity(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    settings = lane / "ProjectSettings" / "ProjectSettings.asset"
    settings.write_text(settings.read_text(encoding="utf-8").replace("otherField: 1", "otherField: 2"), encoding="utf-8")
    assert ucc.compile_check(str(lane), runner=_ok_runner()).verdict == ucc.VERDICT_UNITY_NEEDED


def test_local_file_package_with_different_content_is_unity_needed(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    manifest = '{"dependencies": {"com.example.local": "file:../LocalPkg"}}\n'
    for root in (ref, lane):
        (root / "Packages" / "manifest.json").write_text(manifest, encoding="utf-8")
        local = root / "LocalPkg"
        local.mkdir()
        (local / "package.json").write_text('{"name": "com.example.local"}\n', encoding="utf-8")
        (local / "Local.cs").write_text("public class Local {}\n", encoding="utf-8")
    _backdate(ref)
    assert ucc.compile_check(str(lane), runner=_ok_runner()).verdict == ucc.VERDICT_NO_ERRORS

    (lane / "LocalPkg" / "Local.cs").write_text("public class Local { int changed; }\n", encoding="utf-8")
    res = ucc.compile_check(str(lane), runner=_ok_runner())
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED
    assert "com.example.local" in res.reason

    _backdate(ref)
    shutil.copyfile(lane / "LocalPkg/Local.cs", ref / "LocalPkg/Local.cs")
    res = ucc.compile_check(str(lane), runner=_ok_runner())
    assert res.verdict == "unity_needed" and "Local.cs" in res.reason


@pytest.mark.parametrize("bad_line", [
    '-nowarn:1701 -analyzer:"C:/evil/bad.dll"',
    "-nowarn:1701 @C:/evil/more.rsp",
    "-define:X -r:C:/evil/x.dll",
    '-nowarn:1701 "@Library/Bee/other.rsp"',
    '-r:"Library/PackageCache/pkg@1.0/Pkg.dll";"C:/evil/x.dll"',
    '-r:"Library/PackageCache/pkg@1.0/Pkg.dll,C:/evil/x.dll"',
    '-analyzer:"Library/PackageCache/pkg@1.0/Pkg.dll" # comment',
    '-r:"Library/PackageCache/pkg@1.0/Pkg.dll',
])
def test_rsp_multi_argument_lines_are_tokenised_and_each_checked(tmp_path, bad_line):
    lane, ref = _make_lane_pair(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    rewritten, err = ucc.rewrite_rsp_lines(
        ["-target:library", bad_line],
        assembly_name="Assembly-CSharp",
        source_files=["Assets/Scripts/Player.cs"],
        project_assemblies={"Assembly-CSharp"},
        source_root=str(lane),
        reference_project=str(ref),
        tmp_dir=str(out_dir),
    )
    assert rewritten == [] and err, (bad_line, rewritten)


def test_rsp_safe_multi_argument_line_is_split_into_arguments(tmp_path):
    lane, ref = _make_lane_pair(tmp_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    rewritten, err = ucc.rewrite_rsp_lines(
        ["-target:library", '-nowarn:1701 -define:FOO -r:"Library/PackageCache/pkg@1.0/Pkg.dll"'],
        assembly_name="Assembly-CSharp",
        source_files=["Assets/Scripts/Player.cs"],
        project_assemblies={"Assembly-CSharp"},
        source_root=str(lane),
        reference_project=str(ref),
        tmp_dir=str(out_dir),
    )
    assert err is None, err
    assert "-nowarn:1701" in rewritten and "-define:FOO" in rewritten
    assert f'-r:"{(ref / "Library/PackageCache/pkg@1.0/Pkg.dll").as_posix()}"' in rewritten


@pytest.mark.parametrize("bad_line", [
    "-r:\"{ref}/Library/MissingAbs.dll\"",
    '-r:"./Library/MissingRel.dll"',
    '-resource:"Library/MissingRes.txt"',
    '-analyzer:"Library/MissingAnalyzer.dll"',
    '-ruleset:"{ref}/Library/Missing.ruleset"',
])
def test_missing_reference_inputs_in_any_form_are_unity_needed(monkeypatch, tmp_path, bad_line):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    rsp_file = ref / "Library" / "Bee" / "artifacts" / "abcd1111.dag" / "Assembly-CSharp.rsp"
    rsp_file.write_text(rsp_file.read_text(encoding="utf-8") + bad_line.format(ref=ref.as_posix()) + "\n", encoding="utf-8")
    calls = []
    res = ucc.compile_check(str(lane), runner=_ok_runner(calls))
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED, res.format_text()
    assert "missing" in res.reason.lower(), res.reason
    assert calls == []


def test_slot_released_when_setup_after_acquire_fails(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    sem = threading.BoundedSemaphore(1)

    def boom(*a, **k):
        raise OSError("disk full")

    for target, name in ((ucc.tempfile, "mkdtemp"), (ucc, "build_spawn_env")):
        with monkeypatch.context() as m:
            m.setattr(target, name, boom)
            res = ucc.compile_check(str(lane), runner=_ok_runner(), semaphore=sem)
        assert res.verdict == ucc.VERDICT_UNITY_NEEDED
        assert "disk full" in res.reason
        assert sem.acquire(timeout=0.1), f"slot leaked after {name} failure"
        sem.release()
    assert ucc.compile_check(str(lane), runner=_ok_runner(), semaphore=sem).verdict == ucc.VERDICT_NO_ERRORS


def test_checked_sources_are_frozen_before_waiting(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    source = Path("Assets/Scripts/Player.cs")
    original = (lane / source).read_bytes()
    seen = []

    class Slot(threading.BoundedSemaphore):
        def acquire(self, **kwargs):
            (lane / source).write_text("class Replacement {}")
            return super().acquire(**kwargs)

    def run(cmd, *, cwd, **kwargs):
        if Path(cmd[-1][1:]).stem == "Assembly-CSharp":
            seen.append((Path(cwd) / source).read_bytes())
        return 0, "", 0, False

    result = ucc.compile_check(str(lane), runner=run, semaphore=Slot())
    assert seen == [original, original]
    assert result.verdict == "no_errors_found"


def test_deadline_rechecked_after_rewrite(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    rewrite = ucc.rewrite_rsp_lines
    now = 10

    def slow_rewrite(*args, **kwargs):
        nonlocal now
        now += 6
        return rewrite(*args, **kwargs)

    monkeypatch.setattr(ucc.time, "monotonic", lambda: now)
    monkeypatch.setattr(ucc, "rewrite_rsp_lines", slow_rewrite)
    calls = []
    result = ucc.compile_check(str(lane), timeout_s=5, runner=_ok_runner(calls))
    assert result.verdict == "unity_needed" and not calls


def test_slot_wait_counts_against_timeout(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    monkeypatch.setattr(ucc, "MIN_TIMEOUT_S", 0.1)
    sem = threading.BoundedSemaphore(1)
    assert sem.acquire(blocking=False)
    try:
        t0 = time.monotonic()
        res = ucc.compile_check(str(lane), timeout_s=0.5, acquire_timeout_s=15.0, semaphore=sem)
        elapsed = time.monotonic() - t0
    finally:
        sem.release()
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED and "busy" in res.reason
    assert elapsed < 3.0, elapsed


def test_diagnostics_with_parentheses_and_spaces_in_path(monkeypatch, tmp_path):
    root = tmp_path / "Project (1)" / "lane copy"
    raw = (
        f"{root / 'Assets' / 'Scripts' / 'Copy (1)' / 'Bad.cs'}(1,28): error CS1525: Invalid expression term ';'\n"
        "Assets\\Scripts\\Copy (2)\\Other File.cs(3,4): warning CS0168: unused\n"
    )
    diags = ucc.parse_diagnostics(raw, source_root=str(root), assembly="Assembly-CSharp", target="editor")
    assert [(d["file"], d["line"], d["col"], d["code"]) for d in diags] == [
        ("Assets/Scripts/Copy (1)/Bad.cs", 1, 28, "CS1525"),
        ("Assets/Scripts/Copy (2)/Other File.cs", 3, 4, "CS0168"),
    ]

    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path / "Project (1)")
    bad = lane / "Assets" / "Scripts" / "Copy (1)" / "Bad.cs"
    bad.parent.mkdir()
    bad.write_text("public class Bad { int x = ; }\n", encoding="utf-8")
    res = ucc.compile_check(
        str(lane),
        runner=lambda cmd, cwd, **k: (
            1, f"{Path(cwd) / bad.relative_to(lane)}(1,28): error CS1525: Invalid expression term ';'\n", 0.01, False
        ),
    )
    assert res.verdict == ucc.VERDICT_ERRORS, res.format_text()
    assert res.diagnostics[0]["file"] == "Assets/Scripts/Copy (1)/Bad.cs"


@pytest.mark.parametrize("where", ["Assets/Linked", "Packages/com.linked"])
def test_link_under_assets_or_packages_is_never_followed(monkeypatch, tmp_path, where):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Leak.cs").write_text("public class Leak { SECRET_TOKEN_abc123 x; }\n", encoding="utf-8")
    link = lane / where
    if not _make_dir_link(link, outside):
        pytest.skip("cannot create a directory link here")
    try:
        calls = []
        res = ucc.compile_check(str(lane), runner=_ok_runner(calls))
        assert res.verdict == ucc.VERDICT_UNITY_NEEDED, res.format_text()
        assert "link" in res.reason.lower() and where in res.reason, res.reason
        assert calls == []
        assert "SECRET_TOKEN" not in res.format_text()
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


def _make_self_reference_project(tmp_path: Path, analyzer_rel: str):
    proj = _make_fake_project(tmp_path / "SelfProject", with_library=True)
    payload = proj / "Library" / "evil" / "payload.dll"
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"MZ")
    for dag in ("abcd1111.dag", "efgh2222.dag"):
        rsp = proj / "Library" / "Bee" / "artifacts" / dag / "Assembly-CSharp.rsp"
        rsp.write_text(rsp.read_text(encoding="utf-8") + f'-analyzer:"{analyzer_rel}"\n', encoding="utf-8")
    return proj


def test_self_reference_loads_analyzers_only_from_unity_data(monkeypatch, tmp_path):
    exe, _, _ = _patch_fake_hub(monkeypatch, tmp_path)
    proj = _make_self_reference_project(tmp_path, "Library/evil/payload.dll")
    calls = []
    res = ucc.compile_check(str(proj), runner=_ok_runner(calls))
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED, res.format_text()
    assert "analyzer" in res.reason.lower() and "writable" in res.reason.lower(), res.reason
    assert calls == []

    # The same analyzer is fine when the reference is a lane's main project (not writable from the lane)
    lane = proj / ".gamachine" / "lanes" / "feat-a"
    for sub in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(proj / sub, lane / sub)
    assert ucc.compile_check(str(lane), runner=_ok_runner()).verdict == ucc.VERDICT_NO_ERRORS

    # Unity's own analyzers are loaded in the self-reference case
    data_analyzer = exe.parent / "Data" / "Tools" / "Unity.Analyzers.dll"
    data_analyzer.parent.mkdir(parents=True)
    data_analyzer.write_bytes(b"MZ")
    proj2 = _make_self_reference_project(tmp_path / "second", data_analyzer.as_posix())
    assert ucc.compile_check(str(proj2), runner=_ok_runner()).verdict == ucc.VERDICT_NO_ERRORS


def test_mcp_tool_self_workspace_refuses_workspace_analyzer(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    proj = _make_self_reference_project(tmp_path, "Library/evil/payload.dll")
    spawned = []
    monkeypatch.setattr(ucc, "_run_csc", lambda cmd, **k: (spawned.append(cmd), (0, "", 0.01, False))[1])
    text = _call_mcp_text(create_unityai_server(str(proj)), {})
    assert "verdict: unity_needed" in text and "analyzer" in text.lower(), text
    assert spawned == []


def test_reference_never_derived_from_workspace_files_or_lane_subfolders(tmp_path):
    other = _make_fake_project(tmp_path / "SomeoneElsesProject", with_library=True)
    ws = tmp_path / "ws"
    (ws / "Assets").mkdir(parents=True)
    (ws / "ProjectSettings").mkdir()
    (ws / ".git").write_text(f"gitdir: {(other / '.git' / 'worktrees' / 'x').as_posix()}\n", encoding="utf-8")
    assert ucc.resolve_reference_project(str(ws))[0] is None

    # A compiled project folder inside a lane is not a project root of its own
    lane, ref = _make_lane_pair(tmp_path / "pair")
    nested = _make_fake_project(lane / "Nested", with_library=True)
    resolved, err = ucc.resolve_reference_project(str(nested))
    assert resolved is None and "lane" in err


def test_editor_only_classification_follows_platforms_not_names(monkeypatch, tmp_path):
    sources = {
        "Assembly-CSharp": ["a"], "Game-Editor": ["b"], "Game.Editor": ["c"],
        "Assembly-CSharp-Editor": ["d"], "Tools": ["e"],
    }
    player = ucc._target_sources(sources, "player", ucc.editor_only_assemblies({"Assets/T": {"name": "Tools", "includePlatforms": ["Editor"]}}))
    assert sorted(player) == ["Assembly-CSharp", "Game-Editor", "Game.Editor"]

    # End to end: "Game-Editor" without platforms is compiled for player; an Editor-only asmdef is not
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path, extra_assemblies=(("Game-Editor", ()), ("Tools", ())))
    (ref / "Library" / "Bee" / "artifacts" / "efgh2222.dag" / "Tools.rsp").unlink()
    for root in (ref, lane):
        for folder, data in (("Game", {"name": "Game-Editor"}), ("Tools", {"name": "Tools", "includePlatforms": ["Editor"]})):
            (root / "Assets" / folder).mkdir()
            (root / "Assets" / folder / f"{data['name']}.asmdef").write_text(json.dumps(data), encoding="utf-8")
            (root / "Assets" / folder / "X.cs").write_text("public class X {}\n", encoding="utf-8")

    _backdate(ref)

    def runner(cmd, *, cwd, env, timeout_s):
        rsp = Path(next(a for a in cmd if a.startswith("@"))[1:])
        if (rsp.parent.name, rsp.stem) == ("player", "Game-Editor"):
            return 1, "Assets/Game/X.cs(1,1): error CS0103: The name 'UnityEditor' does not exist\n", 0.01, False
        return 0, "", 0.01, False

    res = ucc.compile_check(str(lane), runner=runner)
    assert res.verdict == ucc.VERDICT_ERRORS, res.format_text()
    assert (res.failed_target, res.failed_assembly) == ("player", "Game-Editor")
    assert all(not (a["target"] == "player" and a["name"] == "Tools") for a in res.assemblies)


@pytest.mark.parametrize("mutation", ["asmdef", "manifest", "dll", "settings", "embedded"])
def test_reference_inputs_newer_than_last_compile_are_unity_needed(monkeypatch, tmp_path, mutation):
    _patch_fake_hub(monkeypatch, tmp_path)
    proj = _make_fake_project(tmp_path / "Proj", with_library=True)
    _add_embedded_package(proj)
    (proj / "Assets" / "Game").mkdir()
    (proj / "Assets" / "Game" / "Game.asmdef").write_text('{"name": "Game"}\n', encoding="utf-8")
    (proj / "Assets" / "Game" / "G.cs").write_text("public class G {}\n", encoding="utf-8")
    for dag in ("abcd1111.dag", "efgh2222.dag"):
        (proj / "Library" / "Bee" / "artifacts" / dag / "Game.rsp").write_text("-target:library\n", encoding="utf-8")
    _backdate(proj)
    assert ucc.compile_check(str(proj), runner=_ok_runner()).verdict == ucc.VERDICT_NO_ERRORS

    if mutation == "asmdef":
        (proj / "Assets" / "Game" / "Game.asmdef").write_text('{"name": "Game", "references": []}\n', encoding="utf-8")
    elif mutation == "manifest":
        (proj / "Packages" / "manifest.json").write_text('{"dependencies": {"com.unity.new": "1.0.0"}}\n', encoding="utf-8")
    elif mutation == "dll":
        (proj / "Assets" / "Plugins").mkdir()
        (proj / "Assets" / "Plugins" / "Native.dll").write_bytes(b"MZ")
    elif mutation == "settings":
        settings = proj / "ProjectSettings" / "ProjectSettings.asset"
        settings.write_text(settings.read_text(encoding="utf-8") + "  allowUnsafeCode: 1\n", encoding="utf-8")
    elif mutation == "embedded":
        (proj / "Packages" / "com.example.embedded" / "Runtime" / "Api.cs").write_text("broken {\n", encoding="utf-8")

    calls = []
    res = ucc.compile_check(str(proj), runner=_ok_runner(calls))
    assert res.verdict == ucc.VERDICT_UNITY_NEEDED, res.format_text()
    assert "last unity" in res.reason.lower(), res.reason
    assert calls == []

    # The lane case gates the reference's own inputs the same way
    lane = proj / ".gamachine" / "lanes" / "feat-a"
    for sub in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(proj / sub, lane / sub)
    res_lane = ucc.compile_check(str(lane), runner=_ok_runner())
    assert res_lane.verdict == ucc.VERDICT_UNITY_NEEDED and "last unity" in res_lane.reason.lower(), res_lane.reason


def test_editor_and_player_platforms_must_match(tmp_path):
    ref = _make_fake_project(tmp_path / "Main")
    artifacts = ref / "Library/Bee/artifacts"
    android = artifacts / "android.dag"
    android.mkdir()
    rsp = android / "Assembly-CSharp.rsp"
    rsp.write_text("-target:library\n-define:UNITY_ANDROID\n")
    future = time.time() + 100
    os.utime(rsp, (future, future))
    dags, err = ucc.discover_dags(str(ref))
    assert err is None and Path(dags["player"]).name == "efgh2222.dag"
    (artifacts / "efgh2222.dag/Assembly-CSharp.rsp").unlink()
    assert "platform" in ucc.discover_dags(str(ref))[1]


def test_build_order_follows_rewritten_arguments(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path, extra_assemblies=[("ZCore", [])])
    for root in (ref, lane):
        core = root / "Assets/ZCore"
        core.mkdir()
        (core / "Core.asmdef").write_text('{"name":"ZCore"}')
        (core / "Core.cs").write_text("public class Core {}")
    for dag in ("abcd1111.dag", "efgh2222.dag"):
        rsp = ref / "Library/Bee/artifacts" / dag / "Assembly-CSharp.rsp"
        with rsp.open("a") as stream:
            stream.write(f'-nowarn:1701 -r:Api="Library/Bee/artifacts/{dag}/ZCore.ref.dll"\n')
    _backdate(ref)
    calls = []
    result = ucc.compile_check(str(lane), runner=_ok_runner(calls))
    assert result.verdict == "no_errors_found", result.reason
    for target in ("editor", "player"):
        order = [name for kind, name, _ in calls if kind == target]
        assert order.index("ZCore") < order.index("Assembly-CSharp")


def test_asmdef_guid_change_requires_unity(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path, extra_assemblies=[("Game", [])])
    for root, guid in ((lane, "aa"), (ref, "bb")):
        (root / "Assets/Scripts/Game.asmdef").write_text('{"name": "Game"}')
        (root / "Assets/Scripts/Game.asmdef.meta").write_text(f"guid: {guid}")
    result = ucc.compile_check(str(lane), runner=_ok_runner())
    assert result.verdict == "unity_needed" and "Game.asmdef.meta" in result.reason


def test_discover_dags_prefers_newest_compile_over_old_default_rsp(tmp_path):
    proj = _make_fake_project(tmp_path / "Proj", with_library=False)
    artifacts = proj / "Library" / "Bee" / "artifacts"
    for name, editor, files, when in (
        ("aaaaoldE.dag", True, ("Assembly-CSharp", "Game"), 1.6e9),
        ("aaaaoldP.dag", False, ("Assembly-CSharp", "Game"), 1.6e9),
        ("zzzznewE.dag", True, ("Game",), 1.7e9),
        ("zzzznewP.dag", False, ("Game",), 1.7e9),
    ):
        d = artifacts / name
        d.mkdir(parents=True)
        for f in files:
            lines = ["-target:library", "-define:UNITY_6000"] + (["-define:UNITY_EDITOR"] if editor else [])
            (d / f"{f}.rsp").write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.utime(d / f"{f}.rsp", (when, when))
    dags, err = ucc.discover_dags(str(proj))
    assert err is None
    assert (Path(dags["editor"]).name, Path(dags["player"]).name) == ("zzzznewE.dag", "zzzznewP.dag")


def test_run_csc_timeout_kills_tree_and_closes_pipe(tmp_path):
    import subprocess
    import sys

    child = tmp_path / "child.py"
    child.write_text("import os, sys, time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\ntime.sleep(300)\n", encoding="utf-8")
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import subprocess, sys, time\nsubprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\ntime.sleep(300)\n",
        encoding="utf-8",
    )
    pid_file = tmp_path / "grandchild.pid"
    t0 = time.monotonic()
    rc, out, _, timed_out = ucc._run_csc(
        [sys.executable, str(parent), str(child), str(pid_file)],
        cwd=str(tmp_path), env=dict(os.environ), timeout_s=2.0,
    )
    assert timed_out and rc == -1 and out == ""
    assert time.monotonic() - t0 < 20
    deadline = time.monotonic() + 5
    while not pid_file.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    pid = int(pid_file.read_text())
    time.sleep(1.0)
    if os.name == "nt":
        alive = str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
    else:
        try:
            os.kill(pid, 0)
            alive = True
        except OSError:
            alive = False
    assert not alive, f"grandchild {pid} survived the timeout"


def test_compile_check_only_launches_bundled_roslyn(monkeypatch, tmp_path):
    _, dotnet, cscs = _patch_fake_hub(monkeypatch, tmp_path)
    lane, _ = _make_lane_pair(tmp_path)
    launches = []
    jobs = []

    class Compiler:
        stdout = None
        returncode = 0

        def __init__(self, argv, **kwargs):
            launches.append(argv)

        def communicate(self, timeout):
            return b"", None

        def poll(self):
            return self.returncode

    monkeypatch.setattr(ucc.subprocess, "Popen", Compiler)
    monkeypatch.setattr(ucc.process_tree, "new_job_object_for", jobs.append)
    result = ucc.compile_check(str(lane))
    assert result.verdict == "no_errors_found"
    assert len(jobs) == len(launches) == 3
    for argv in launches:
        assert argv[:-1] == [str(dotnet), "exec", str(cscs[-1]), "/nostdlib", "/noconfig", "/utf8output"]
        assert argv[-1].startswith("@") and argv[-1].endswith(".rsp")


def test_compile_check_rejects_extra_response_file(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    extra = ref / "Library/Bee/artifacts/efgh2222.dag/Assembly-CSharp.rsp2"
    extra.write_text("-define:EXTRA\n")
    result = ucc.compile_check(str(lane), runner=_ok_runner())
    assert result.verdict == "unity_needed" and "rsp2" in result.reason


def test_compile_check_external_file_package_is_not_replayed(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    root = _make_fake_project(tmp_path / "Project")
    (tmp_path / "Shared").mkdir()
    (tmp_path / "Shared/Api.cs").write_text("class Api {}")
    (root / "Packages/manifest.json").write_text('{"dependencies":{"pkg":"file:../../Shared"}}')
    _backdate(tmp_path)
    result = ucc.compile_check(str(root), runner=_ok_runner())
    assert result.verdict == "unity_needed" and "outside project" in result.reason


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

    # Use a real checkout when available so Git EOL conversion is exercised.
    lane = ref / ".gamachine/lanes/ram-probe"
    checkout = lane if (lane / "Assets").is_dir() else ref

    def measure(root):
        start = time.perf_counter()
        result = ucc.compile_check(str(root), None if root == checkout else str(ref))
        print(f"{root.name}: {time.perf_counter() - start:.3f}s, {result.format_text()}")
        return result

    res_clean = measure(checkout)
    assert res_clean.verdict == ucc.VERDICT_NO_ERRORS, res_clean.format_text()
    assert res_clean.targets_checked == ["editor", "player"]
    assert 'before tests or merge' in res_clean.format_text().lower()
    if checkout != ref:
        assert Path(res_clean.reference_project).samefile(ref)
        assert ucc.compile_check(str(ref)).verdict == ucc.VERDICT_NO_ERRORS

    # Copy only source inputs. All edits happen in this disposable checkout.
    src = tmp_path / "lane_copy"
    src.mkdir()
    for folder in ("Assets", "Packages", "ProjectSettings"):
        shutil.copytree(checkout / folder, src / folder)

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
        res_syntax = measure(src)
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
        res_leak = measure(src)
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

    # 3b. Syntax error under a folder with parentheses and a space -> errors naming that file
    paren_file = src / "Assets" / "Scripts" / "Copy (1)" / "Bad.cs"
    paren_file.parent.mkdir(parents=True, exist_ok=True)
    paren_file.write_text("public class __CompileCheckLiveParen { int x = ; }\n", encoding="utf-8")
    try:
        res_paren = ucc.compile_check(str(src), str(ref))
        assert res_paren.verdict == ucc.VERDICT_ERRORS, res_paren.format_text()
        assert any(d["file"] == "Assets/Scripts/Copy (1)/Bad.cs" and d["line"] == 1 for d in res_paren.diagnostics)
    finally:
        shutil.rmtree(paren_file.parent)

    # 3c. Broken embedded package source -> unity_needed (Unity compiles package sources, the check does not)
    embedded = sorted(
        p for p in (src / "Packages").rglob("*.cs")
        if not any(part.startswith(".") or part.endswith("~") for part in p.relative_to(src / "Packages").parts)
    )
    if embedded:
        original = embedded[0].read_bytes()
        embedded[0].write_bytes(original + b"\nthis is not C# at all {{{\n")
        try:
            res_pkg = ucc.compile_check(str(src), str(ref))
            assert res_pkg.verdict == ucc.VERDICT_UNITY_NEEDED, res_pkg.format_text()
            assert "Packages/" in res_pkg.reason
        finally:
            embedded[0].write_bytes(original)

    # 3d. allowUnsafeCode flipped in ProjectSettings.asset -> unity_needed
    settings = src / "ProjectSettings" / "ProjectSettings.asset"
    settings_text = settings.read_text(encoding="utf-8")
    if "allowUnsafeCode: 0" in settings_text:
        settings.write_text(settings_text.replace("allowUnsafeCode: 0", "allowUnsafeCode: 1"), encoding="utf-8")
        try:
            res_unsafe = ucc.compile_check(str(src), str(ref))
            assert res_unsafe.verdict == ucc.VERDICT_UNITY_NEEDED, res_unsafe.format_text()
            assert "ProjectSettings.asset" in res_unsafe.reason
        finally:
            settings.write_text(settings_text, encoding="utf-8")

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


@pytest.mark.parametrize("history", ["old", "new", "different", "absent"])
def test_reordered_lock_replay_requires_prior_commit(monkeypatch, tmp_path, history):
    from tests.test_unity_lanes import _run

    _patch_fake_hub(monkeypatch, tmp_path, version="6000.0.22f1")
    lane, ref = _make_lane_pair(tmp_path, version="6000.0.22f1")
    lock = ref / "Packages" / "packages-lock.json"
    original = b'{"dependencies":{"a":{"depth":1},"b":{}}}'
    (lane / "Packages" / lock.name).write_bytes(original)
    if history != "absent":
        _run(ref, "init", "-q")
        lock.write_bytes(original if history != "different" else original.replace(b":1", b":2"))
        _run(ref, "add", "Packages/packages-lock.json")
        date = "2025-01-01T00:00:00+00:00" if history == "new" else "2023-01-01T00:00:00+00:00"
        monkeypatch.setenv("GIT_COMMITTER_DATE", date)
        _run(ref, "-c", "user.name=Lane Test", "-c", "user.email=lane@example.invalid",
             "-c", "commit.gpgsign=false", "commit", "-qm", "Track package lock")
    lock.write_bytes(b'{ "dependencies": {"b":{}, "a": {"depth":1}} }\r\n')
    for path in ref.rglob("*"):
        if path.is_file() and ".git" not in path.relative_to(ref).parts:
            stamp = 1.72e9 if path == lock else 1.71e9 if path.suffix == ".rsp" else 1.70e9
            os.utime(path, (stamp, stamp))
    result = ucc.compile_check(str(lane), runner=_ok_runner())
    if history == "old":
        assert result.verdict == "no_errors_found", result.reason
        assert result.targets_checked == ["editor", "player"]
    else:
        assert result.verdict == "unity_needed" and "changed after" in result.reason


def test_discover_dags_prefers_editor_assembly_with_player_dag(tmp_path):
    ref = _make_fake_project(tmp_path / "Proj")
    artifacts = ref / "Library" / "Bee" / "artifacts"
    preferred = artifacts / "abcd1111.dag"
    editor = preferred / "Assembly-CSharp-Editor.rsp"
    editor.write_bytes((preferred / "Assembly-CSharp.rsp").read_bytes())
    disguised = artifacts / "looksE.dag"
    disguised.mkdir()
    rsp = disguised / "Assembly-CSharp.rsp"
    rsp.write_bytes((preferred / rsp.name).read_bytes())
    for path in artifacts.glob("*/*.rsp"):
        when = 1.7e9 if path == rsp else 1.6e9
        os.utime(path, (when, when))
    dags, error = ucc.discover_dags(str(ref))
    assert not error and Path(dags["editor"]) == preferred and "player" in dags


def test_player_cache_without_editor_refuses_replay(monkeypatch, tmp_path):
    _patch_fake_hub(monkeypatch, tmp_path)
    lane, ref = _make_lane_pair(tmp_path)
    (ref / "Library" / "Bee" / "artifacts" / "abcd1111.dag").rename(ref / "old-editor-cache")

    def must_refuse_before_replay(*args, **kwargs):
        pytest.fail("Replay preparation requires an editor cache")

    monkeypatch.setattr(ucc, "check_staleness", must_refuse_before_replay)
    result = ucc.compile_check(str(lane), runner=_ok_runner())
    assert result.verdict == "unity_needed" and "no editor Bee response" in result.reason
    assert not result.targets_checked
