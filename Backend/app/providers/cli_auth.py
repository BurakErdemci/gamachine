"""Non-interactive subscription CLI sign-in checks."""
import asyncio
import os
import signal
import sys

from providers.cli_base import BaseCLIProvider, cli_job
from providers.oneshot_cli import resolve_general_cli
from spawn_env import build_spawn_env

_STATUS_ARGS = {
    "claude": ("auth", "status"),
    "codex": ("login", "status"),
    "agy": ("login", "--status"),
}
_UNSUPPORTED_STATUS_MARKERS = (
    b"unknown command",
    b"unknown option",
    b"unrecognized subcommand",
    b"unrecognized argument",
    b"unexpected argument",
    b"invalid choice",
)


async def kill_cli_probe_tree(proc):
    """Stop the CLI and children that may still hold the captured pipes."""
    from usage_limits import _kill_probe

    if proc.returncode is None:
        await _kill_probe(proc)
    elif sys.platform == "win32":
        # A child can inherit the pipes before the launcher is assigned to the job.
        from process_tree import collect_descendants, kill_pids

        await kill_pids(collect_descendants(proc.pid))
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


async def cli_auth_status(family: str, env: dict | None = None, timeout: float = 15.0) -> bool | None:
    args = _STATUS_ARGS.get(family)
    if args is None:
        return None

    from usage_limits import _CREATIONFLAGS, _NEW_SESSION, _neutral_cwd

    proc = job = None
    finished = False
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
            job = cli_job(proc)
            stdout, stderr = await proc.communicate()
            finished = True
        if proc.returncode == 0:
            return True
        if proc.returncode != 1:
            return None

        # Older CLIs can also exit 1 when they do not support the status probe.
        output = (stdout + b"\n" + stderr).lower()
        if any(marker in output for marker in _UNSUPPORTED_STATUS_MARKERS):
            return None
        return False
    except (TimeoutError, OSError):
        return None
    finally:
        try:
            if proc is not None and not finished:
                await kill_cli_probe_tree(proc)
        finally:
            if job is not None:
                job.close()
