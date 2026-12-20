"""Non-interactive subscription CLI sign-in checks."""
import asyncio

from providers.cli_base import BaseCLIProvider
from providers.oneshot_cli import resolve_general_cli
from spawn_env import build_spawn_env

_STATUS_ARGS = {
    "claude": ("auth", "status"),
    "codex": ("login", "status"),
    "agy": ("login", "--status"),
}


async def cli_auth_status(family: str, env: dict | None = None, timeout: float = 15.0) -> bool | None:
    args = _STATUS_ARGS.get(family)
    if args is None:
        return None

    from usage_limits import _CREATIONFLAGS, _NEW_SESSION, _kill_probe, _neutral_cwd

    proc = None
    try:
        executable = resolve_general_cli(family)
        if family == "agy":
            from providers.agy_provider import AgyProvider
            from providers.agy_session import _updater_env

            agy = AgyProvider._agy_binary()
            if agy != "agy":
                executable = agy
        if executable is None:
            return None

        spawn_env = build_spawn_env(family=family, overrides=env)
        if env is not None:
            # An isolated caller can deliberately omit a setting from its environment.
            for key in spawn_env.keys() - env.keys():
                spawn_env.pop(key)
        if family == "agy":
            spawn_env.update(_updater_env())

        async with asyncio.timeout(timeout):
            proc = await asyncio.create_subprocess_exec(
                *BaseCLIProvider._resolve_exec([executable, *args]),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, env=spawn_env, cwd=_neutral_cwd(),
                creationflags=_CREATIONFLAGS, start_new_session=_NEW_SESSION,
            )
            stdout, stderr = await proc.communicate()
        # Older CLI versions can use exit code 1 for an unsupported status command.
        # The captured streams can contain account identity and never leave this probe.
        output = (stdout + b"\n" + stderr).lower()
        if b"unknown" in output or b"unrecognized" in output:
            return None
        return {0: True, 1: False}.get(proc.returncode)
    except (TimeoutError, OSError):
        return None
    finally:
        if proc is not None and proc.returncode is None:
            await _kill_probe(proc)
