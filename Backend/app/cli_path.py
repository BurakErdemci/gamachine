import logging
import os
import sys

from managed_node import order_path, windows_path_key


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
    missing = [path for path in extra_paths if path and path not in current_paths]
    # Windows hands GUI apps the user's full PATH, so its order stays first: a missing
    # directory put in front shadowed a newer CLI further down (measured 20 Dec 2026: a
    # stale ~/.gemini/bin/agy 1.5.9 beat LocalAppData/agy/bin 1.6.1 and broke sign-in).
    # macOS GUI apps get a bare PATH, where the Homebrew directories must win.
    paths = current_paths + missing if sys.platform == "win32" else missing + current_paths
    os.environ["PATH"] = order_path(os.pathsep.join(paths), sys.platform)


def refresh_path_from_registry() -> None:
    """Append installer-added Windows PATH entries while keeping process PATH order."""
    if sys.platform != "win32":
        return

    try:
        import winreg

        current = os.environ.get("PATH", "")
        seen = {windows_path_key(path) for path in current.split(";")}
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
                    if path and (path_key := windows_path_key(path)) not in seen:
                        additions.append(path)
                        seen.add(path_key)
            except FileNotFoundError:
                _logger.debug("No Windows PATH value in %s\\%s", hive, subkey)
            except Exception:
                _logger.warning("Could not read Windows PATH from %s\\%s", hive, subkey, exc_info=True)

        if additions:
            updated = ";".join([current, *additions] if current else additions)
            os.environ["PATH"] = order_path(updated, "win32", separator=";")
    except Exception:
        _logger.warning("Could not refresh Windows PATH", exc_info=True)
