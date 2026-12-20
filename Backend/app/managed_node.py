"""Paths and commands for the Node runtime and npm prefix supplied by Electron."""
import ntpath
import os
import sys
from pathlib import Path


def node_dir() -> Path | None:
    value = os.environ.get("GAMACHINE_NODE_DIR")
    return Path(value) if value else None


def cli_prefix() -> Path | None:
    value = os.environ.get("GAMACHINE_CLI_PREFIX")
    return Path(value) if value else None


def cli_bin_dir(platform: str | None = None) -> Path | None:
    prefix = cli_prefix()
    if prefix is None:
        return None
    return prefix if (platform or sys.platform) == "win32" else prefix / "bin"


def node_executable(platform: str | None = None) -> Path | None:
    directory = node_dir()
    if directory is None:
        return None
    return directory / ("node.exe" if (platform or sys.platform) == "win32" else "node")


def npm_cli_js(platform: str | None = None) -> Path | None:
    directory = node_dir()
    if directory is None:
        return None
    root = directory if (platform or sys.platform) == "win32" else directory.parent / "lib"
    return root / "node_modules" / "npm" / "bin" / "npm-cli.js"


def path_dirs(platform: str | None = None) -> tuple[str, str]:
    prefix = cli_bin_dir(platform)
    runtime = node_dir()
    return (
        str(prefix) if prefix is not None and prefix.is_dir() else "",
        str(runtime) if runtime is not None and runtime.is_dir() else "",
    )


def windows_path_key(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path.strip().strip('"')))


def order_path(path: str, platform: str | None = None, separator: str = os.pathsep) -> str:
    platform = platform or sys.platform
    prefix, runtime = path_dirs(platform)
    if not prefix and not runtime:
        return path
    key = windows_path_key if platform == "win32" else os.path.normpath
    managed = {key(entry) for entry in (prefix, runtime) if entry}
    entries = [entry for entry in path.split(separator) if entry and key(entry) not in managed]
    if prefix:
        entries.insert(0, prefix)
    if runtime and key(runtime) != key(prefix):
        entries.append(runtime)
    return separator.join(entries)


def is_available(platform: str | None = None) -> bool:
    node = node_executable(platform)
    npm = npm_cli_js(platform)
    return cli_prefix() is not None and node is not None and npm is not None and node.is_file() and npm.is_file()


def managed_npm_install_cmd(package: str, platform: str | None = None) -> list[str] | None:
    prefix = cli_prefix()
    if prefix is None or not is_available(platform):
        return None
    return [
        str(node_executable(platform)), str(npm_cli_js(platform)), "install", "--global",
        "--prefix", str(prefix), "--cache", str(prefix.parent / "npm-cache"), package,
    ]
