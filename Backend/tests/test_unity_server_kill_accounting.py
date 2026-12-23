"""A silent Unity MCP server death names its killer, and a run of deaths ends in a retry, not a permanent give-up.

Fake processes and a fake process table only: nothing here starts uvx, taskkill or a real kill.
"""
import asyncio
import json
import os
import subprocess
import sys

import pytest

import process_tree
from tests.unity_boundary import unity_os  # noqa: F401
from unity_ai_mcp import unity_mcp_manager as um
from unity_ai_mcp.mcp_port_guard import terminate_port_listeners

MCP_PID = 4_000_001


def run(coro):
    return asyncio.run(coro)


def diag_records(event):
    path = um.unity_diag_path()
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [r for r in map(json.loads, f) if r["event"] == event]


@pytest.fixture
def mgr(unity_os, monkeypatch):
    manager = unity_os.manager()
    manager.enabled = True
    manager.process = unity_os.process(returncode=None, pid=MCP_PID)
    monkeypatch.setattr(um, "unity_mcp_manager", manager)
    getattr(process_tree, "_RECENT_KILLS", []).clear()
    return manager, unity_os


@pytest.fixture
def process_table(monkeypatch):
    """pid -> parent: the backend (100) started uvx (MCP_PID), which started the server (5000);
    7000 is an unrelated tree and 8000 a shell that started uvx's parent chain's sibling."""
    parents = {100: 1, MCP_PID: 100, 5000: MCP_PID, 7000: 100, 7001: 7000, 8000: 100}
    monkeypatch.setattr(process_tree, "_parent_map_windows", lambda names=None: (names or {}).update(
        {p: "fake.exe" for p in parents}) or parents)
    monkeypatch.setattr(process_tree, "_parent_map_posix", lambda: parents)
    return parents


@pytest.fixture
def table(process_table, monkeypatch):
    monkeypatch.setattr(process_tree, "_describe_pid", lambda pid, names, parents: {
        "pid": pid, "image": "fake.exe", "exe": "C:/fake.exe", "ppid": parents.get(pid)})
    return process_table


def test_kill_accounting_line_flags_the_mcp_server(mgr, table):
    process_tree.note_kill("site-a", [MCP_PID])
    process_tree.note_kill("site-b", [7000])
    process_tree.note_kill("site-c", [8000, 100])  # 100 is the backend: the MCP server is under it
    lines = {r["site"]: r for r in diag_records("kill_accounting")}
    assert lines["site-a"]["mcp_in_targets"] is True and lines["site-a"]["mcp_pid"] == MCP_PID
    assert lines["site-a"]["targets"] == [{"pid": MCP_PID, "image": "fake.exe", "exe": "C:/fake.exe", "ppid": 100}]
    assert lines["site-b"]["mcp_in_targets"] is False
    assert lines["site-c"]["mcp_in_targets"] is True and MCP_PID in lines["site-c"]["mcp_hit_pids"]


def test_kill_accounting_flags_a_target_whose_descendant_is_the_server(mgr, table):
    table[MCP_PID] = 7001  # uvx is now under the 7000 tree
    process_tree.note_kill("tree", [7000])
    assert diag_records("kill_accounting")[-1]["mcp_in_targets"] is True


def test_kill_site_writes_its_line_before_the_kill(mgr, table, monkeypatch):
    seen = []

    class FakeKiller:
        def __init__(self, args, **kwargs):
            seen.append(("kill", [r["site"] for r in diag_records("kill_accounting")]))

    monkeypatch.setattr(process_tree.subprocess, "Popen", FakeKiller)
    monkeypatch.setattr(process_tree.os, "kill", lambda pid, sig: seen.append(("kill", [
        r["site"] for r in diag_records("kill_accounting")])))
    process_tree._kill_pids_sync([MCP_PID])
    assert seen == [("kill", ["process_tree._kill_pids_sync"])]


def test_exit_line_carries_the_recent_kills(mgr, table):
    manager, boundary = mgr
    process_tree.note_kill("site-a", [MCP_PID])
    manager.process.exit(1)
    manager._note_exit(manager.process, "test")
    (exit_line,) = diag_records("server_exit")
    assert exit_line["pid"] == MCP_PID and exit_line["returncode"] == 1
    assert exit_line["parent_pid"] == os.getpid()
    assert [k["site"] for k in exit_line["recent_kills"]] == ["site-a"]
    assert exit_line["recent_kills"][0]["mcp_in_targets"] is True


def test_exit_line_keeps_only_the_last_five_kills_of_the_last_two_minutes(mgr, table):
    manager, _ = mgr
    for n in range(7):
        process_tree.note_kill(f"site-{n}", [7000])
    old = process_tree._RECENT_KILLS[0]
    process_tree._RECENT_KILLS[0] = (old[0] - 500, old[1])  # site-0 happened long ago
    manager.process.exit(1)
    manager._note_exit(manager.process, "test")
    sites = [k["site"] for k in diag_records("server_exit")[0]["recent_kills"]]
    assert sites == [f"site-{n}" for n in range(2, 7)]




SECRET_CMDLINES = ('uvx.exe https://user:pass@host/repo.git ghp_abcdefghijklmnop123456 '
                   '--token "a b c" --api-key sk-ant-zzz accessToken=s3cr3t')


def test_kill_accounting_line_carries_no_command_line_arguments(mgr, process_table, monkeypatch):
    """The line names the executable and parent, never argv (it can hold URLs with credentials and tokens)."""
    monkeypatch.setattr(process_tree, "_cmdline_windows", lambda pid: SECRET_CMDLINES, raising=False)
    monkeypatch.setattr(process_tree, "_exe_path_windows", lambda pid: "C:/tools/uvx.exe", raising=False)

    ps_calls = []

    def fake_ps(argv, **kwargs):
        ps_calls.append(list(argv))
        wanted = [a for i, a in enumerate(argv) if i and argv[i - 1] == "-o"]
        if any(k in w for w in wanted for k in ("args", "command", "cmd")):
            out = "uvx " + SECRET_CMDLINES
        elif any(w.startswith("comm") for w in wanted):
            out = "/usr/local/bin/uvx"
        else:
            out = "uvx " + SECRET_CMDLINES
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    monkeypatch.setattr(process_tree.subprocess, "run", fake_ps)
    process_tree.note_kill("argv-site", [MCP_PID, 7000])
    path = um.unity_diag_path()
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    for fragment in ("user:pass", "ghp_", "a b c", "sk-ant", "s3cr3t", "--token", "--api-key"):
        assert fragment not in raw
    target = diag_records("kill_accounting")[-1]["targets"][0]
    assert set(target) == {"pid", "image", "exe", "ppid"} and target["ppid"] == 100
    asked = [a for call in ps_calls for i, a in enumerate(call) if i and call[i - 1] == "-o"]
    assert not any(k in a for a in asked for k in ("args", "command", "cmd"))


def sites_so_far():
    return [r["site"] for r in diag_records("kill_accounting")]


class FakeKillBoundary:
    """Stands in for every kill primitive; records which accounting lines existed when it fired."""

    def __init__(self, monkeypatch):
        self.seen = []

        class Result:
            returncode = 0

            async def wait(inner):
                return 0

        async def spawn(*args, **kwargs):
            self.seen.append(sites_so_far())
            return Result()

        def popen(*args, **kwargs):
            self.seen.append(sites_so_far())
            return Result()

        monkeypatch.setattr(process_tree.asyncio, "create_subprocess_exec", spawn)
        monkeypatch.setattr(process_tree.subprocess, "Popen", popen)
        monkeypatch.setattr(process_tree.os, "kill", lambda pid, sig: self.seen.append(sites_so_far()))


class FakeTarget:
    pid = 7000

    def kill(self):
        pass


def test_kill_pids_writes_its_line_before_killing(mgr, table, monkeypatch):
    boundary = FakeKillBoundary(monkeypatch)
    run(process_tree.kill_pids([7000]))
    assert boundary.seen == [["process_tree.kill_pids"]]


def test_end_tree_writes_its_line_before_killing(mgr, table, monkeypatch):
    FakeKillBoundary(monkeypatch)
    target = FakeTarget()
    seen = []
    target.kill = lambda: seen.append(sites_so_far())
    monkeypatch.setattr(process_tree, "_descendants_of", lambda proc: [])
    run(process_tree.end_tree(target))
    assert seen == [["process_tree.end_tree"]]


def test_end_tree_sync_writes_its_line_before_killing(mgr, table, monkeypatch):
    FakeKillBoundary(monkeypatch)
    target = FakeTarget()
    seen = []
    target.kill = lambda: seen.append(sites_so_far())
    monkeypatch.setattr(process_tree, "_descendants_of", lambda proc: [])
    process_tree.end_tree_sync(target)
    assert seen == [["process_tree.end_tree_sync"]]


@pytest.mark.skipif(sys.platform != "win32", reason="taskkill sites are Windows paths")
def test_usage_limits_probe_kill_is_accounted(mgr, table, monkeypatch):
    import usage_limits as ul
    seen = []

    class Proc:
        pid = 7000
        returncode = None
        stdin = None

        def kill(self):
            pass

        async def wait(self):
            self.returncode = 0

    monkeypatch.setattr(ul.subprocess, "run", lambda *a, **k: seen.append(sites_so_far()))
    run(ul._kill_probe(Proc()))
    assert seen == [["usage_limits._kill_probe"]]


@pytest.mark.skipif(sys.platform != "win32", reason="taskkill sites are Windows paths")
def test_chat_titles_kill_is_accounted(mgr, table, monkeypatch):
    from agentic import chat_titles as ct
    seen = []

    class Killer:
        async def wait(self):
            return 0

    async def spawn(*args, **kwargs):
        seen.append(sites_so_far())
        return Killer()

    class Proc:
        pid = 7000
        returncode = 0

        async def wait(self):
            return 0

    monkeypatch.setattr(ct.asyncio, "create_subprocess_exec", spawn)
    run(ct._kill_tree(Proc()))
    assert seen == [["chat_titles._kill_tree"]]


@pytest.mark.skipif(sys.platform != "win32", reason="taskkill sites are Windows paths")
def test_installer_kill_is_accounted(mgr, table, monkeypatch):
    from connectors import installer as inst
    seen = []

    class Proc:
        pid = 7000

        def poll(self):
            return None

        def kill(self):
            pass

    monkeypatch.setattr(inst.subprocess, "run", lambda *a, **k: seen.append(sites_so_far()))
    inst.kill_tree(Proc())
    assert seen == [["installer.kill_tree"]]


def test_port_guard_kill_is_accounted(mgr, table, monkeypatch):
    from unity_ai_mcp import mcp_port_guard as guard
    seen = []
    monkeypatch.setattr(guard.sys, "platform", "linux")
    monkeypatch.setattr(guard, "process_creation_time", lambda pid: 100)
    monkeypatch.setattr(guard.os, "kill", lambda pid, sig: seen.append(sites_so_far()))
    assert guard._terminate(MCP_PID, 100) is True
    assert seen == [["mcp_port_guard._terminate"]]
    assert diag_records("kill_accounting")[-1]["mcp_in_targets"] is True


def test_stop_server_terminate_and_kill_are_accounted(mgr, table, monkeypatch):
    from unity_ai_mcp import mcp_port_guard as guard
    manager, boundary = mgr
    seen, swept = [], []
    server = manager.process
    manager._started_process = (server, 100)
    monkeypatch.setattr(guard, "process_creation_time", {MCP_PID: 100, 5000: 101}.get)
    monkeypatch.setattr(guard, "_terminate", lambda pid, created: swept.append((pid, created)) or True)
    server.terminate = lambda: seen.append(("terminate", sites_so_far()))  # never exits: wait times out

    def kill():
        seen.append(("kill", sites_so_far()))
        server.returncode = -9

    def wait(timeout=None):
        if server.returncode is None:
            raise subprocess.TimeoutExpired("uvx", timeout)
        return server.returncode

    server.kill = kill
    server.wait = wait
    manager.stop_server("test")
    assert seen == [("terminate", ["unity_mcp_manager.stop_server.terminate"]),
                    ("kill", ["unity_mcp_manager.stop_server.terminate", "unity_mcp_manager.stop_server.kill"])]
    assert diag_records("kill_accounting")[0]["mcp_in_targets"] is True
    assert swept == [(5000, 101)]  # the server under uvx, which no listener query names here


def test_recent_kills_drop_records_older_than_the_window(mgr, table):
    process_tree.note_kill("old", [7000])
    process_tree.note_kill("new", [7000])
    first = process_tree._RECENT_KILLS[0]
    process_tree._RECENT_KILLS[0] = (first[0] - 500, first[1])
    assert [k["site"] for k in process_tree.recent_kills(120, 5)] == ["new"]
    assert [k["site"] for k in process_tree.recent_kills(1000, 5)] == ["old", "new"]


@pytest.mark.parametrize("broken", ["diag", "table", "describe", "pids"])
def test_note_kill_never_raises_into_the_kill_path(mgr, table, monkeypatch, broken):
    def boom(*args, **kwargs):
        raise RuntimeError("accounting broke")

    if broken == "diag":
        monkeypatch.setattr(um, "unity_diag", boom)
    elif broken == "table":
        monkeypatch.setattr(process_tree, "_parent_map_windows", boom)
        monkeypatch.setattr(process_tree, "_parent_map_posix", boom)
    elif broken == "describe":
        monkeypatch.setattr(process_tree, "_describe_pid", boom)
    boundary = FakeKillBoundary(monkeypatch)
    pids = [None, "x"] if broken == "pids" else [7000]
    process_tree._kill_pids_sync(pids)
    run(process_tree.kill_pids(pids))
    process_tree.note_kill("direct", pids)
    if broken != "pids":
        assert len(boundary.seen) == 2  # both kills still fired


def test_a_stop_right_after_the_start_takes_the_unborn_server_with_it(mgr, monkeypatch):
    """On Windows a child can appear between the first snapshot and termination."""
    from unity_ai_mcp import mcp_port_guard as guard

    manager, _ = mgr
    server = manager.process
    manager._started_process = (server, 100)
    parents = {5000: MCP_PID}

    def terminate():
        parents[5001] = 5000
        server.returncode = 1

    killed = []
    monkeypatch.setattr(server, "terminate", terminate)
    monkeypatch.setattr(guard.sys, "platform", "win32")
    monkeypatch.setattr(guard, "process_creation_time", {MCP_PID: 100, 5000: 101, 5001: 102}.get)
    monkeypatch.setattr(guard, "process_table", lambda: parents.copy())
    monkeypatch.setattr(guard, "_terminate", lambda pid, created: killed.append((pid, created)) or True)
    monkeypatch.setattr(process_tree, "note_kill", lambda *args: None)
    manager.stop_server()
    assert killed == [(5001, 102), (5000, 101)]


@pytest.mark.parametrize("case", ["older-grandchild", "reused-root", "reused-root-exited", "unreadable-child"])
def test_stop_checks_creation_order_at_every_edge(mgr, monkeypatch, case):
    from unity_ai_mcp import mcp_port_guard as guard

    manager, _ = mgr
    server = manager.process
    manager._started_process = (server, 100)
    parents = {5000: MCP_PID, 5001: 5000, 5002: 5000, 5003: 5001}
    stamps = {MCP_PID: 100, 5000: 110, 5001: 105, 5002: 112, 5003: 113}
    if case.startswith("reused-root"):
        stamps[MCP_PID] = 101
    if case == "reused-root-exited":
        server.exit(0)
    if case == "unreadable-child":
        del stamps[5001]
    killed = []
    monkeypatch.setattr(guard, "process_table", lambda: parents, raising=False)
    monkeypatch.setattr(guard, "process_creation_time", stamps.get, raising=False)
    monkeypatch.setattr(guard, "_terminate", lambda pid, *stamp: killed.append(pid) or True)
    monkeypatch.setattr(process_tree, "collect_descendants", lambda pid: list(parents))
    monkeypatch.setattr(process_tree, "_kill_pids_sync", killed.extend)
    if case.startswith("reused-root"):
        def unexpected_cleanup(*args, **kwargs):
            pytest.fail("A recycled root cannot authorize a port sweep")

        monkeypatch.setattr(guard, "terminate_port_listeners", unexpected_cleanup)
    manager.stop_server()
    if case == "older-grandchild":
        assert killed == [5002, 5000]
    else:
        assert killed == []
    assert server.calls == ([] if case.startswith("reused-root") else ["terminate", "wait"])


@pytest.mark.parametrize("helper_exited", [True, False])
def test_unreadable_helper_does_not_protect_the_verified_listener(mgr, monkeypatch, helper_exited):
    from unity_ai_mcp import mcp_port_guard as guard

    manager, _ = mgr
    server = manager.process
    manager._started_process = (server, 100)
    listener, helper = 5000, 5001
    parents = {MCP_PID: 100, listener: MCP_PID, helper: MCP_PID}
    stamps = {MCP_PID: 100, listener: 101}

    def stamp(pid):
        if pid == helper and helper_exited:
            parents.pop(helper, None)
        return stamps.get(pid)

    killed = []
    monkeypatch.setattr(guard, "process_creation_time", stamp)
    monkeypatch.setattr(guard, "process_table", lambda: parents.copy())
    monkeypatch.setattr(guard, "terminate_port_listeners", terminate_port_listeners)
    monkeypatch.setattr(guard, "list_listening_pids", lambda port: [listener, helper] if not killed else [helper])
    monkeypatch.setattr(guard, "query_process", lambda pid: guard.ProcessInfo(pid, MCP_PID, "ours") if pid == listener else None)
    monkeypatch.setattr(guard, "_server_command", lambda info, port: info.command == "ours")
    monkeypatch.setattr(guard, "_terminate", lambda pid, created: killed.append((pid, created)) or True)
    monkeypatch.setattr(process_tree, "note_kill", lambda *args: None)
    manager.stop_server()

    assert server.calls == ["terminate", "wait"]
    assert killed == [(listener, 101)]
