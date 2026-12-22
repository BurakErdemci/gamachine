"""Check the starter files survive the embedded package copy."""
import json
from pathlib import Path

from unity_ai_mcp.unity_mcp_manager import UnityMCPManager


def test_embedded_package_copies_workshop_templates(tmp_path):
    package = Path(__file__).resolve().parents[2] / "unity-mcp" / "MCPForUnity"
    workspace = tmp_path / "project"
    (workspace / "Packages").mkdir(parents=True)
    (workspace / "Packages" / "manifest.json").write_text(json.dumps({"dependencies": {}}), encoding="utf-8")
    manager = UnityMCPManager.__new__(UnityMCPManager)
    manager.local_mcp_source = str(package)

    manager._ensure_package_copy(str(workspace))

    installed = workspace / "Packages" / "com.coplaydev.unity-mcp"
    for name in ("SceneProgram.cs", "Tune.cs"):
        relative = Path("Templates~") / name
        assert (installed / relative).read_bytes() == (package / relative).read_bytes()
