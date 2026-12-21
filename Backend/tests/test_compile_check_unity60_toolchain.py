"""Discovery of the Unity 6000.0 Roslyn installation without launching Unity."""

import sys
from pathlib import Path

import pytest

import unity_compile_check as ucc
import unity_lanes


@pytest.fixture
def unity_install(tmp_path, monkeypatch):
    version = "6000.0.42f1"
    project_settings = tmp_path / "Project" / "ProjectSettings"
    project_settings.mkdir(parents=True)
    (project_settings / "ProjectVersion.txt").write_text(f"m_EditorVersion: {version}\n", encoding="utf-8")
    hub = tmp_path / "Hub"
    editor = Path(unity_lanes._exe_under(str(hub), version))
    editor.parent.mkdir(parents=True)
    editor.touch()
    monkeypatch.setattr(unity_lanes, "_hub_roots", lambda: [str(hub)])
    data = Path(ucc._data_dir_candidates(str(editor), sys.platform)[0])
    return project_settings.parent, editor, data


def _add_files(data, *relative_paths):
    paths = [data / relative for relative in relative_paths]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return paths


_DOTNET = "dotnet.exe" if sys.platform == "win32" else "dotnet"
_RUNTIME_HOST = f"NetCoreRuntime/{_DOTNET}"
_RUNTIME_COMPILER = "DotNetSdkRoslyn/csc.dll"


def test_discovers_unity_6000_0_without_an_sdk(unity_install):
    project, editor, data = unity_install
    host, compiler = _add_files(data, _RUNTIME_HOST, _RUNTIME_COMPILER)

    toolchain, error = ucc.discover_toolchain(str(project))

    assert error is None
    assert toolchain == ucc.Toolchain("6000.0.42f1", str(editor), str(data), str(host), str(compiler))


def test_uses_dotnet_sdk_when_both_layouts_are_present(unity_install):
    project, _, data = unity_install
    _add_files(data, _RUNTIME_HOST, _RUNTIME_COMPILER)
    sdk_host, sdk_compiler = _add_files(
        data, f"DotNetSdk/{_DOTNET}", "DotNetSdk/sdk/8.0.318/Roslyn/bincore/csc.dll",
    )

    toolchain, error = ucc.discover_toolchain(str(project))

    assert error is None
    assert toolchain is not None
    assert Path(toolchain.dotnet) == sdk_host
    assert Path(toolchain.csc) == sdk_compiler


def test_uses_runtime_when_the_sdk_is_incomplete(unity_install):
    project, _, data = unity_install
    _add_files(data, f"DotNetSdk/{_DOTNET}")
    host, compiler = _add_files(data, _RUNTIME_HOST, _RUNTIME_COMPILER)

    toolchain, error = ucc.discover_toolchain(str(project))

    assert error is None
    assert toolchain is not None
    assert Path(toolchain.dotnet) == host
    assert Path(toolchain.csc) == compiler


@pytest.mark.parametrize("present", [_RUNTIME_COMPILER, _RUNTIME_HOST])
def test_incomplete_unity_6000_0_layout_reports_both_layouts(unity_install, present):
    project, _, data = unity_install
    _add_files(data, present)

    toolchain, error = ucc.discover_toolchain(str(project))

    assert toolchain is None
    assert error is not None
    assert f"DotNetSdk/{_DOTNET}" in error
    assert "DotNetSdk/sdk/*/Roslyn/bincore/csc.dll" in error
    assert _RUNTIME_HOST in error
    assert _RUNTIME_COMPILER in error
