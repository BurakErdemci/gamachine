import logging
import ntpath
import os
import sys

from managed_node import path_dirs


_logger = logging.getLogger(__name__)


def _local_appdata() -> str:
    return os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local"))


def agy_windows_bin_dirs() -> tuple[str, str]:
    return (
        os.path.join(_local_appdata(), "agy", "bin"),
        os.path.join(os.path.expanduser("~"), ".gemini", "bin"),
    )


def add_startup_paths() -> None:
    """Add common CLI install directories for GUI-launched processes."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA", os.path.expanduser("~\\AppData\\Roaming"))
        local_appdata = _local_appdata()
        extra_paths = [
            os.path.join(appdata, "npm"),
            os.path.join(os.path.expanduser("~"), ".local", "bin"),
            os.path.join(local_appdata, "Microsoft", "WindowsApps"),
            os.path.join(local_appdata, "Programs"),
            *agy_windows_bin_dirs(),
        ]
    else:
        extra_paths = [
            os.path.expanduser("~/.local/bin"),
            "/opt/homebrew/bin", "/opt/homebrew/sbin",
            "/usr/local/bin", "/usr/local/sbin",
            os.path.expanduser("~/.npm-global/bin"),
            os.path.expanduser("~/bin"),
        ]
    current_paths = os.environ.get("PATH", "").split(os.pathsep)
    preferred = path_dirs(sys.platform)
    if preferred:
        key = _path_key if sys.platform == "win32" else os.path.normpath
        managed_keys = {key(path) for path in preferred}
        extra_paths = [path for path in extra_paths if key(path) not in managed_keys]
        current_paths = [path for path in current_paths if key(path) not in managed_keys]
    os.environ["PATH"] = os.pathsep.join(
        preferred + [path for path in extra_paths if path and path not in current_paths] + current_paths
    )


def _path_key(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path.strip().strip('"')))


def refresh_path_from_registry() -> None:
    """Append installer-added Windows PATH entries while keeping process PATH order."""
    if sys.platform != "win32":
        return

    try:
        import winreg

        current = os.environ.get("PATH", "")
        seen = {_path_key(path) for path in current.split(";")}
        additions = []
        for hive, subkey in (
            (winreg.HKEY_CURRENT_USER, "Environment"),
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    value, value_type = winreg.QueryValueEx(key, "Path")
                if value_type == winreg.REG_EXPAND_SZ:
                    value = winreg.ExpandEnvironmentStrings(value)
                for path in value.split(";"):
                    path = path.strip().strip('"')
                    if path and (path_key := _path_key(path)) not in seen:
                        additions.append(path)
                        seen.add(path_key)
            except FileNotFoundError:
                _logger.debug("No Windows PATH value in %s\\%s", hive, subkey)
            except Exception:
                _logger.warning("Could not read Windows PATH from %s\\%s", hive, subkey, exc_info=True)

        if additions:
            os.environ["PATH"] = ";".join([current, *additions] if current else additions)
    except Exception:
        _logger.warning("Could not refresh Windows PATH", exc_info=True)
