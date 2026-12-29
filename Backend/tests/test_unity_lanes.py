import os
import stat
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import unity_lanes as ul  # noqa: E402

GB = 1024 ** 3


def _run(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def project(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    (proj / "Assets").mkdir(parents=True)
    (proj / "ProjectSettings").mkdir()
    (proj / "Packages").mkdir()
    (proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.1.2f1\n")
    (proj / "Packages" / "manifest.json").write_text("{}")
    (proj / "Assets" / "a.txt").write_text("x")
    _run(proj, "init", "-q")
    # merge_lane runs git with the spawn allowlist env (no GIT_AUTHOR_*), so the merge commit needs a
    # repo-local identity; CI runners have no global one.
    _run(proj, "config", "user.name", "t")
    _run(proj, "config", "user.email", "t@t")
    _run(proj, "add", "-A")
    _run(proj, "commit", "-q", "-m", "init")
    calls = []
    monkeypatch.setattr(ul, "_install_package", lambda d: calls.append(d) or True)
    proj_s = str(proj)
    proj_s_calls = calls
    monkeypatch.setattr(ul, "_calls", proj_s_calls, raising=False)
    return proj_s


def _branches(project):
    out = subprocess.run(["git", "-C", project, "branch", "--list", "--format=%(refname:short)", "gamachine/*"],
                         capture_output=True, text=True).stdout
    return out.split()


def test_validate_name():
    assert ul.validate_name("lane-1") == "lane-1"
    for bad in ("", "-a", "A", "a_b", "a" * 33, "a/b", ".."):
        with pytest.raises(ValueError):
            ul.validate_name(bad)


def test_lane_dir():
    assert ul.lane_dir("/p", "x") == os.path.join("/p", ".gamachine", "lanes", "x")


@pytest.mark.parametrize(
    ("previous_port", "previous_auto_start", "enabled"),
    [(18080, True, True), (18081, False, True), (18080, True, False)],
    ids=["port-changed", "mcp-reenabled", "mcp-disabled"],
)
async def test_reopened_lane_uses_current_mcp_settings(project, monkeypatch, previous_port, previous_auto_start, enabled):
    import asyncio
    from importlib import import_module
    from unittest.mock import Mock

    from agentic import subagents

    mcp = import_module("unity_ai_mcp.unity_mcp_manager")
    manager = mcp.UnityMCPManager()
    manager.mcp_port = previous_port
    manager.enabled = True
    monkeypatch.setattr(mcp, "unity_mcp_manager", manager)
    monkeypatch.setattr(manager, "_get_uvx", lambda: "")
    monkeypatch.delenv("GAMACHINE_NO_UNITY_MCP", raising=False)
    lane = ul.create_lane(project, "one")
    manager._write_autoconnect_settings(lane.dir, auto_start=previous_auto_start)
    if not enabled:
        from routes import mcp_routes
        from tools import unity_mcp_tools

        monkeypatch.setattr(mcp_routes, "unity_mcp_manager", manager)
        monkeypatch.setattr(manager, "is_running", lambda: False)
        monkeypatch.setattr(unity_mcp_tools, "unload_unity_tools", Mock())
        mcp_routes.stop_mcp()
        assert manager._read_autoconnect(lane.dir)["autoStart"] is False
    manager.mcp_port = 18081

    row = {"id": 1, "parent_conv": 2, "child_conv": 3, "name": "one", "status": subagents.DONE}
    db = Mock()
    db.get_subagent.return_value = row
    db.get_conversation_owner.return_value = 1
    db.get_conversation_workspace.return_value = lane.dir
    db.lane_operation.return_value = None
    db.lane_operations.return_value = []
    settings_at_start = []

    def start(record, running, starting):
        settings_at_start.append(manager._read_autoconnect(record.dir))

    for name in ("_LANES", "_CHILD_LANE", "_LANE_TASKS", "_STOP_TASKS", "_OPEN_FAILS",
                 "_LANE_STARTED", "_LANE_FAILED", "_ADMISSION_LOCKS"):
        monkeypatch.setattr(subagents, name, {})
    monkeypatch.setattr(subagents, "_ADMITTED_LANES", set())
    monkeypatch.setattr(subagents, "_DB", db)
    monkeypatch.setattr(subagents, "_start_editor_sync", start)
    monkeypatch.setattr(subagents, "_deliver", Mock())
    monkeypatch.setattr(ul, "wait_ready", Mock())
    start_turn = Mock(return_value="started")
    monkeypatch.setattr(subagents.turn_runner, "start_background_turn", start_turn)

    assert subagents.message(2, 1, "Continue editing")["status"] == "started"
    await asyncio.wait_for(subagents._LANE_TASKS[3], timeout=10)

    assert len(settings_at_start) == 1
    assert settings_at_start[0]["port"] == 18081
    assert manager.enabled is enabled
    assert settings_at_start[0]["autoStart"] is enabled
    start_turn.assert_called_once_with(3, "Continue editing", "user")


def test_lane_checkout_supplies_only_missing_smudge(project):
    from pathlib import Path

    root = Path(project)
    (root / ".gitattributes").write_text(
        "a.txt filter=strip.game\nb.txt filter=both\n", encoding="utf-8")
    (root / "Assets/b.txt").write_text("input", encoding="utf-8")
    _run(project, "add", "-A")
    _run(project, "commit", "-qm", "Add filtered files")
    for driver in ("strip.game", "both"):
        _run(project, "config", f"filter.{driver}.clean", "cat")
        _run(project, "config", f"filter.{driver}.required", "true")
    _run(project, "config", "filter.both.smudge", "sed s/input/output/")
    config = root / ".git/config"
    before = config.read_bytes()
    lane = ul.create_lane(project, "filtered")
    assert (Path(lane.dir) / "Assets/a.txt").read_text() == "x"
    assert (Path(lane.dir) / "Assets/b.txt").read_text() == "output"
    assert config.read_bytes() == before


def test_create_lane_and_exclude_once(project):
    a = ul.create_lane(project, "one")
    b = ul.create_lane(project, "two")
    assert os.path.isfile(os.path.join(a.dir, "Assets", "a.txt"))
    assert a.branch == "gamachine/one" and a.state == "created" and a.pid is None
    assert sorted(_branches(project)) == ["gamachine/one", "gamachine/two"]
    assert ul._calls == [a.dir, b.dir]
    exclude = open(os.path.join(project, ".git", "info", "exclude")).read().splitlines()
    assert exclude.count(".gamachine/") == 1


def test_editorless_settings_are_work_and_late_files_survive_refresh(project):
    lane = ul.create_lane(project, "settings", editorless=True)
    settings = os.path.join(lane.dir, "ProjectSettings", "New.asset")
    with open(settings, "w") as f:
        f.write("settings")
    assert ul.pending_helper_work(lane.dir, editorless=True) == ["ProjectSettings/New.asset"]
    late = os.path.join(lane.dir, "Assets", "Later.cs")

    def refresh():
        with open(late, "w") as f:
            f.write("class Later {}")
        return {"verdict": "clean"}

    result = ul.merge_lane(project, lane, commit_pending=True, operation_id="settings", refresh=refresh)
    assert result["result"] == "merged" and result["retained_for_review"]
    assert os.path.isfile(late) and not os.path.exists(os.path.join(project, "Assets", "Later.cs"))
    assert os.path.isfile(os.path.join(project, "ProjectSettings", "New.asset"))


def test_create_refuses_existing_and_non_unity(project, tmp_path):
    ul.create_lane(project, "one")
    with pytest.raises(ul.LaneError):
        ul.create_lane(project, "one")
    with pytest.raises(ul.LaneError):
        ul.create_lane(str(tmp_path), "x")


def test_create_install_failure_rolls_back(project, monkeypatch):
    monkeypatch.setattr(ul, "_install_package", lambda d: False)
    with pytest.raises(ul.LaneError):
        ul.create_lane(project, "bad")
    assert not os.path.exists(ul.lane_dir(project, "bad"))
    assert _branches(project) == []


def test_create_without_commit(tmp_path, monkeypatch):
    proj = tmp_path / "p"
    (proj / "Assets").mkdir(parents=True)
    (proj / "ProjectSettings").mkdir()
    _run(proj, "init", "-q")
    monkeypatch.setattr(ul, "_install_package", lambda d: True)
    with pytest.raises(ul.LaneError):
        ul.create_lane(str(proj), "x")


def test_remove_keeps_branch_unless_asked(project):
    a = ul.create_lane(project, "one")
    ul.remove_lane(project, a)
    assert not os.path.exists(a.dir)
    assert _branches(project) == ["gamachine/one"]
    b = ul.create_lane(project, "two")
    ul.remove_lane(project, b, delete_branch=True)
    assert _branches(project) == ["gamachine/one"]


def test_remove_refuses_escape(project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("k")
    rec = ul.LaneRecord(name="evil", dir=ul.lane_dir(project, "evil"), branch="gamachine/evil")
    os.makedirs(ul.lanes_root(project), exist_ok=True)
    if sys.platform == "win32":
        res = subprocess.run(["cmd", "/c", "mklink", "/J", rec.dir, str(outside)], capture_output=True)
        if res.returncode != 0:
            pytest.skip("junction not available")
    else:
        try:
            os.symlink(outside, rec.dir)
        except OSError:
            pytest.skip("symlink not available")
    with pytest.raises(ul.LaneError):
        ul.remove_lane(project, rec)
    assert (outside / "keep.txt").exists()
    # a record pointing at a sibling of the lanes folder is refused too
    rec2 = ul.LaneRecord(name="x", dir=str(outside), branch="gamachine/x")
    with pytest.raises(ul.LaneError):
        ul.remove_lane(project, rec2)
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "rmdir", rec.dir], capture_output=True)
    else:
        os.unlink(rec.dir)


def test_memory_refusal():
    reason = ul.memory_refusal(13.5 * GB, 4, starting_lanes=1)
    assert all(word in reason for word in ("available memory", "13.5", "14", "import", "editorless"))
    assert "ölçülemedi" in ul.memory_refusal(None, 0)
    assert ul.memory_refusal(8 * GB - 1, 0)
    assert "şerit başına 6 GB" in ul.memory_refusal(8 * GB - 1, 0)
    assert ul.memory_refusal(8 * GB, 0) is None
    assert ul.memory_refusal(9 * GB, 2, starting_lanes=0) is None
    assert ul.memory_refusal(14 * GB - 1, 0, starting_lanes=1)
    assert ul.memory_refusal(14 * GB, 0, starting_lanes=1) is None


def test_free_memory_is_int_or_none():
    v = ul.free_memory_bytes()
    assert v is None or v > 0


def test_resolve_unity_exe(tmp_path, monkeypatch):
    proj = tmp_path / "p"
    (proj / "ProjectSettings").mkdir(parents=True)
    (proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.1.2f1\nm_EditorVersionWithRevision: x\n")
    hub = tmp_path / "hub"
    exe = ul._exe_under(str(hub), "6000.1.2f1")
    monkeypatch.setattr(ul, "_hub_roots", lambda: [str(tmp_path / "none"), str(hub)])
    with pytest.raises(ul.LaneError) as e:
        ul.resolve_unity_exe(str(proj))
    assert "6000.1.2f1" in str(e.value)
    os.makedirs(os.path.dirname(exe))
    open(exe, "w").close()
    assert ul.resolve_unity_exe(str(proj)) == exe


@pytest.mark.parametrize("version", [
    "..\\..\\evil", "../../evil", "C:\\Windows\\System32", "/usr/bin", "\\\\host\\share\\x", "6000.1.2f1/../../x",
])
def test_resolve_unity_exe_refuses_a_version_that_is_a_path(tmp_path, monkeypatch, version):
    proj = tmp_path / "p"
    (proj / "ProjectSettings").mkdir(parents=True)
    (proj / "ProjectSettings" / "ProjectVersion.txt").write_text(f"m_EditorVersion: {version}\n")
    hub = tmp_path / "hub" / "Editor"
    hub.mkdir(parents=True)
    monkeypatch.setattr(ul, "_hub_roots", lambda: [str(hub)])
    monkeypatch.setattr(ul.os.path, "isfile", lambda _p: True)  # any joined path would "exist"
    with pytest.raises(ul.LaneError, match="geçersiz"):
        ul.resolve_unity_exe(str(proj))


def test_expected_instance_hash_vector():
    # sha1("C:/proj/.gamachine/lanes/a/Assets")[:16]; Unity's dataPath uses forward slashes
    if sys.platform == "win32":
        assert ul.expected_instance_hash("C:\\proj\\.gamachine\\lanes\\a") == "1a894e514b7909ab"
        assert ul.expected_instance_hash("C:/proj/.gamachine/lanes/a/") == "1a894e514b7909ab"
    else:
        import hashlib
        want = hashlib.sha1(b"/proj/.gamachine/lanes/a/Assets").hexdigest()[:16]
        assert ul.expected_instance_hash("/proj/.gamachine/lanes/a") == want


class FakeProc:
    def __init__(self, rc=None):
        self.pid = 4242
        self.rc = rc
        self.terminated = False

    def poll(self):
        return self.rc

    def terminate(self):
        self.terminated = True
        self.rc = 0

    def kill(self):
        self.rc = -9

    def wait(self, timeout=None):
        return self.rc


@pytest.fixture
def lane(project, monkeypatch):
    monkeypatch.setattr(ul, "resolve_unity_exe", lambda d: "UNITY")
    monkeypatch.setattr(ul, "_windows_editor_version", lambda exe: (6000, 6, 8))
    return ul.create_lane(project, "one")


def test_start_editor_refuses_on_memory(lane):
    with pytest.raises(ul.LaneError):
        ul.start_editor(lane, free_bytes=GB, popen=lambda *a, **k: FakeProc())
    assert lane.state == "created"


def test_start_editor_requires_lane_id_for_session_local_mcp(lane):
    lane.name = "  "
    with pytest.raises(ul.LaneError, match="MCP"):
        ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **kw: pytest.fail("spawned"))


def test_start_editor_spawn(lane):
    seen = {}

    def fake_popen(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return FakeProc()

    ul.start_editor(lane, free_bytes=10 * GB, popen=fake_popen)
    assert seen["argv"][:4] == ["UNITY", "-batchmode", "-projectPath", lane.dir]
    assert seen["argv"][4] == "-logFile" and seen["argv"][5].endswith("gamachine-lane.log")
    assert seen["kw"]["env"]["UNITY_MCP_ALLOW_BATCH"] == "1"
    assert seen["kw"]["env"]["GAMACHINE_LANE_ID"] == "one"
    if sys.platform == "win32":
        assert seen["kw"]["creationflags"] & 0x08000000
        assert seen["argv"].count("-useTestPrefs") == 1
    else:
        assert "-useTestPrefs" not in seen["argv"]
    assert lane.pid == 4242 and lane.state == "starting"
    if lane.job is not None:
        lane.job.close()
        lane.job = None


def _started(lane, proc):
    lane.proc, lane.pid, lane.state = proc, proc.pid, "starting"


def test_wait_ready(lane):
    _started(lane, FakeProc())
    want = ul.expected_instance_hash(lane.dir)
    answers = iter([[], [{"hash": "zzz"}], [{"hash": want, "project": "p"}]])
    ul.wait_ready(lane, lambda: next(answers), sleep=lambda s: None)
    assert lane.state == "ready"


def test_wait_ready_timeout_includes_log_tail(lane):
    _started(lane, FakeProc())
    os.makedirs(os.path.dirname(ul.lane_log_path(lane.dir)), exist_ok=True)
    with open(ul.lane_log_path(lane.dir), "w") as fh:
        fh.write("".join(f"line{i}\n" for i in range(50)))
    t = [0.0]

    def clock():
        t[0] += 100
        return t[0]

    with pytest.raises(ul.LaneError) as e:
        ul.wait_ready(lane, lambda: [], timeout_s=300, sleep=lambda s: None, clock=clock)
    assert lane.state == "failed"
    assert "line49" in str(e.value) and "line30" in str(e.value) and "line29" not in str(e.value)


def test_wait_ready_process_exited(lane):
    _started(lane, FakeProc(rc=1))
    with pytest.raises(ul.LaneError):
        ul.wait_ready(lane, lambda: [], sleep=lambda s: None)
    assert lane.state == "failed"


def test_stop_editor_removes_lockfile(lane):
    proc = FakeProc()
    _started(lane, proc)
    lock = os.path.join(lane.dir, "Temp", "UnityLockfile")
    os.makedirs(os.path.dirname(lock))
    open(lock, "w").close()
    ul.stop_editor(lane)
    assert proc.terminated and lane.state == "stopped" and lane.pid is None
    assert not os.path.exists(lock)


def test_remove_running_lane_stops_it(lane):
    proc = FakeProc()
    _started(lane, proc)
    project = os.path.dirname(os.path.dirname(os.path.dirname(lane.dir)))
    ul.remove_lane(project, lane)
    assert proc.terminated and not os.path.exists(lane.dir)


def test_validate_name_refuses_newline_and_device_names():
    for bad in ("abc\n", "con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt9", "COM1"):
        with pytest.raises(ValueError):
            ul.validate_name(bad)


def test_lanes_root_junction_outside_project_refused(project, tmp_path, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("junction test is Windows-only")
    outside = tmp_path / "outside_gamachine"
    outside.mkdir()
    link = os.path.join(project, ".gamachine")
    res = subprocess.run(["cmd", "/c", "mklink", "/J", link, str(outside)], capture_output=True)
    if res.returncode != 0:
        pytest.skip("junction not available")
    git_calls = []
    monkeypatch.setattr(
        ul,
        "_git",
        lambda *a, **k: git_calls.append(a) or subprocess.CompletedProcess(a, 1, "", "mock"),
    )
    try:
        with pytest.raises(ul.LaneError):
            ul.create_lane(project, "one")
        assert git_calls == []
        rec = ul.LaneRecord(name="one", dir=ul.lane_dir(project, "one"), branch="gamachine/one")
        with pytest.raises(ul.LaneError):
            ul.remove_lane(project, rec)
        assert git_calls == []
    finally:
        subprocess.run(["cmd", "/c", "rmdir", link], capture_output=True)


def test_start_editor_refuses_double_start_and_allows_after_exit(lane):
    proc1 = FakeProc(rc=None)
    ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: proc1)
    try:
        with pytest.raises(ul.LaneError, match="zaten çalışıyor"):
            ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: (_ for _ in ()).throw(AssertionError("spawned")))
        assert lane.proc is proc1
        proc1.rc = 0
        proc2 = FakeProc(rc=None)
        ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: proc2)
        assert lane.proc is proc2
    finally:
        if lane.job is not None:
            lane.job.close()
            lane.job = None


def test_start_and_stop_editor_job_lifecycle(lane, monkeypatch):
    class FakeJob:
        def __init__(self):
            self.terminated = False
            self.closed = False

        def terminate(self):
            self.terminated = True

        def close(self):
            self.closed = True

    job = FakeJob()
    monkeypatch.setattr(ul.process_tree, "new_job_object_for", lambda _p: job)
    ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: FakeProc())
    assert lane.job is job
    ul.stop_editor(lane)
    assert job.terminated and job.closed and lane.job is None


def test_wait_ready_ignores_other_lane_hash_and_accepts_own(lane):
    _started(lane, FakeProc())
    other_hash = ul.expected_instance_hash(lane.dir + "-other")
    t = [0.0]

    def clock():
        t[0] += 100
        return t[0]

    with pytest.raises(ul.LaneError):
        ul.wait_ready(lane, lambda: [{"hash": other_hash}], timeout_s=300, sleep=lambda s: None, clock=clock)
    assert lane.state == "failed"

    _started(lane, FakeProc())
    own_hash = ul.expected_instance_hash(lane.dir)
    ul.wait_ready(lane, lambda: [{"hash": other_hash}, {"hash": own_hash}], sleep=lambda s: None)
    assert lane.state == "ready"


def test_resolve_unity_exe_refuses_exe_outside_hub_root(tmp_path, monkeypatch):
    proj = tmp_path / "p"
    (proj / "ProjectSettings").mkdir(parents=True)
    (proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.1.2f1\n")
    hub = tmp_path / "hub"
    exe = ul._exe_under(str(hub), "6000.1.2f1")
    os.makedirs(os.path.dirname(exe))
    open(exe, "w").close()
    outside_exe = str(tmp_path / "outside" / "Unity.exe")
    orig_realpath = os.path.realpath
    monkeypatch.setattr(
        ul.os.path,
        "realpath",
        lambda p: outside_exe if os.path.normcase(p) == os.path.normcase(exe) else orig_realpath(p),
    )
    monkeypatch.setattr(ul, "_hub_roots", lambda: [str(hub)])
    with pytest.raises(ul.LaneError):
        ul.resolve_unity_exe(str(proj))


def test_remove_lane_refuses_mismatched_basename(project):
    two = ul.create_lane(project, "two")
    rec = ul.LaneRecord(name="one", dir=two.dir, branch="gamachine/one")
    with pytest.raises(ul.LaneError):
        ul.remove_lane(project, rec)
    assert os.path.isdir(two.dir)


def test_create_lane_reuses_existing_branch_and_rollback_preserves_it(project, monkeypatch):
    a = ul.create_lane(project, "one")
    ul.remove_lane(project, a)
    assert _branches(project) == ["gamachine/one"]

    b = ul.create_lane(project, "one")
    assert b.branch == "gamachine/one" and os.path.isdir(b.dir)

    ul.remove_lane(project, b)
    monkeypatch.setattr(ul, "_install_package", lambda _d: False)
    with pytest.raises(ul.LaneError):
        ul.create_lane(project, "one")
    assert not os.path.exists(ul.lane_dir(project, "one"))
    assert _branches(project) == ["gamachine/one"]


def test_resolve_unity_exe_accepts_china_version(tmp_path, monkeypatch):
    proj = tmp_path / "p"
    (proj / "ProjectSettings").mkdir(parents=True)
    (proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.20f1c1\n")
    hub = tmp_path / "hub"
    exe = ul._exe_under(str(hub), "2022.3.20f1c1")
    os.makedirs(os.path.dirname(exe))
    open(exe, "w").close()
    monkeypatch.setattr(ul, "_hub_roots", lambda: [str(hub)])
    assert ul.resolve_unity_exe(str(proj)) == exe


def test_start_editor_passes_starting_lanes_to_memory_gate(lane):
    with pytest.raises(ul.LaneError):
        ul.start_editor(
            lane,
            free_bytes=13 * GB,
            running=0,
            starting=1,
            popen=lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not spawn")),
        )
    assert lane.state == "created"


def test_wait_ready_probe_retries_then_succeeds(lane):
    _started(lane, FakeProc())
    want = ul.expected_instance_hash(lane.dir)
    seen = []
    probe_answers = iter([False, False, True])

    def fake_probe(inst):
        seen.append((inst, lane.state))
        return next(probe_answers)

    ul.wait_ready(
        lane,
        lambda: [{"hash": want, "project": "Proj"}],
        sleep=lambda s: None,
        probe=fake_probe,
    )
    assert lane.state == "ready"
    assert len(seen) == 3
    assert all(st == "starting" for _, st in seen)
    assert seen[0][0] == {"hash": want, "project": "Proj"}


def test_wait_ready_probe_never_succeeds_times_out(lane):
    _started(lane, FakeProc())
    want = ul.expected_instance_hash(lane.dir)
    t = [0.0]

    def clock():
        t[0] += 100
        return t[0]

    with pytest.raises(ul.LaneError):
        ul.wait_ready(
            lane,
            lambda: [{"hash": want, "project": "Proj"}],
            timeout_s=300,
            sleep=lambda s: None,
            clock=clock,
            probe=lambda inst: False,
        )
    assert lane.state == "failed"


def test_wait_ready_license_error_by_exit_code_198(lane):
    _started(lane, FakeProc(rc=198))
    with pytest.raises(ul.LaneError) as e:
        ul.wait_ready(lane, lambda: [], sleep=lambda s: None)
    assert lane.state == "failed"
    assert str(e.value) == (
        "Unity lisansı bulunamadı: Unity Hub'ı açıp oturum açın ve "
        "lisansın etkin olduğunu kontrol edin, sonra tekrar deneyin."
    )


def test_wait_ready_license_error_by_log_line(lane):
    _started(lane, FakeProc(rc=1))
    os.makedirs(os.path.dirname(ul.lane_log_path(lane.dir)), exist_ok=True)
    with open(ul.lane_log_path(lane.dir), "w", encoding="utf-8") as fh:
        fh.write("License check...\nNo valid Unity Editor license found. Please activate.\n")
    with pytest.raises(ul.LaneError) as e:
        ul.wait_ready(lane, lambda: [], sleep=lambda s: None)
    assert lane.state == "failed"
    assert "Unity lisansı bulunamadı" in str(e.value)


def test_stop_editor_waits_for_process_and_retries_lockfile_removal(lane, monkeypatch):
    class WaitSpyProc(FakeProc):
        def __init__(self):
            super().__init__(rc=0)  # already has rc (e.g. job.terminate ran first)
            self.wait_timeouts = []

        def wait(self, timeout=None):
            self.wait_timeouts.append(timeout)
            return self.rc

    proc = WaitSpyProc()
    _started(lane, proc)
    lock = os.path.join(lane.dir, "Temp", "UnityLockfile")
    os.makedirs(os.path.dirname(lock), exist_ok=True)
    open(lock, "w").close()

    orig_remove = os.remove
    remove_attempts = [0]

    def flaky_remove(path):
        if os.path.normcase(path) == os.path.normcase(lock):
            remove_attempts[0] += 1
            if remove_attempts[0] == 1:
                raise PermissionError("locked by dying process")
        return orig_remove(path)

    sleeps = []
    monkeypatch.setattr(ul.os, "remove", flaky_remove)
    ul.stop_editor(lane, sleep=sleeps.append)

    assert proc.wait_timeouts == [10]
    assert remove_attempts[0] == 2
    assert sleeps == [0.5]
    assert not os.path.exists(lock)
    assert lane.state == "stopped"


def test_stop_editor_skips_wait_when_proc_is_none(lane):
    lane.proc = None
    lane.state = "starting"
    ul.stop_editor(lane, sleep=lambda s: None)
    assert lane.state == "stopped"


class _FakeRegistry:
    def __init__(self, initial=None):
        self.store = dict(initial or {})
        self.writes = []

    def read_all(self):
        return dict(self.store)

    def write(self, name, data):
        self.writes.append((name, data))
        self.store[name] = data


@pytest.fixture(autouse=True)
def _isolate_hub_registry(monkeypatch):
    monkeypatch.setattr(ul, "_registry", _FakeRegistry())


def _lane_reg_bytes(path, *, backslashes=False, trailing_slash=False, upper=False):
    text = os.path.abspath(path).replace("\\", "/")
    if trailing_slash and not text.endswith("/"):
        text += "/"
    if backslashes:
        text = text.replace("/", "\\")
    if upper:
        text = text.upper()
    return (text + "\x00").encode("utf-8")


@pytest.mark.parametrize("version", [(2021, 3, 0), (6000, 0, 42)], ids=["2021.3.0f1", "6000.0.42f1"])
def test_windows_lane_leaves_live_editor_prefs_alone(project, tmp_path, monkeypatch, version):
    import contextlib
    import types

    lane = ul.create_lane(project, "one")
    exe = tmp_path / "Unity.exe"
    exe.write_bytes(b"launcher")
    normal = r"Software\Unity Technologies\Unity Editor 5.x"
    testing = normal + " Automated Testing"

    def read_version(path, resource):
        assert path == str(exe) and resource == "\\"
        major, minor, patch = version
        return {"ProductVersionMS": (major << 16) | minor, "ProductVersionLS": (patch << 16) | 1234}

    monkeypatch.setitem(sys.modules, "pywintypes", types.SimpleNamespace(error=OSError))
    monkeypatch.setitem(sys.modules, "win32api", types.SimpleNamespace(GetFileVersionInfo=read_version))
    monkeypatch.setattr(ul, "resolve_unity_exe", lambda d: str(exe))
    monkeypatch.setattr(ul.process_tree, "new_job_object_for", lambda proc: None)
    monkeypatch.setattr(ul, "_registry", ul._WinRegistry())
    monkeypatch.setattr(sys, "platform", "win32")
    path = "LastUsedProjectPath_h1"
    color = "Scene/Background_h2"
    url = "MCPForUnity.HttpUrl_h3"
    count = "unity.editor_session_count_h4"
    stores = {
        normal: {path: b"main", color: b"red", url: b"main-url", count: 42},
        testing: {path: b"previous-test"},
    }
    opened = []

    def open_key(root, name, reserved, access):
        opened.append(name)
        return contextlib.nullcontext(stores[name])

    def enum_value(store, idx):
        if idx >= len(store):
            raise OSError
        key, value = list(store.items())[idx]
        return key, value, 3 if isinstance(value, bytes) else 4

    monkeypatch.setitem(sys.modules, "winreg", types.SimpleNamespace(
        HKEY_CURRENT_USER=1, KEY_READ=2, KEY_SET_VALUE=4, REG_BINARY=3,
        OpenKey=open_key, EnumValue=enum_value,
        SetValueEx=lambda store, name, _, kind, value: store.update({name: value}),
    ))

    def spawn(argv, **kwargs):
        assert "-batchmode" in argv and kwargs["env"]["GAMACHINE_LANE_ID"] == "one"
        assert "-cleanTestPrefs" not in argv
        target = stores[testing if "-useTestPrefs" in argv else normal]
        # Even a direct EditorPrefs write outside the MCP wrapper belongs to the test store.
        target.update({path: _lane_reg_bytes(lane.dir), color: b"blue", url: b"lane-url", count: 1})
        return FakeProc()

    ul.start_editor(lane, free_bytes=10 * GB, popen=spawn)
    assert stores[normal] == {path: b"main", color: b"red", url: b"main-url", count: 42}
    stores[normal][color] = b"green"
    del stores[normal][count]
    stores[normal][path] = _lane_reg_bytes(lane.dir)
    ul.wait_ready(lane, lambda: [{"hash": ul.expected_instance_hash(lane.dir)}])
    stores[testing][path] = _lane_reg_bytes(lane.dir)
    ul.stop_editor(lane)
    assert stores[normal] == {path: _lane_reg_bytes(lane.dir), color: b"green", url: b"main-url"}
    assert stores[testing][path] == b"previous-test"
    assert set(opened) == {testing}


@pytest.mark.parametrize("sibling_markers", [False, True], ids=["no-sibling", "damaged-sibling"])
def test_windows_lane_refuses_unknown_prefs_support(project, tmp_path, monkeypatch, sibling_markers):
    lane = ul.create_lane(project, "one")
    exe = tmp_path / "Unity.exe"
    exe.write_bytes(b"-useTestPrefs\0")
    if sibling_markers:
        exe.with_suffix(".dll").write_bytes(b"-useTestPrefs\0" + ul._HUB_KEY.encode() + b"\0")
    monkeypatch.setattr(ul, "resolve_unity_exe", lambda d: str(exe))
    monkeypatch.setattr(ul, "_registry", _FakeRegistry({}))
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(ul.LaneError, match="Cannot read the version.*EditorPrefs"):
        ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **kw: pytest.fail("spawned"))
    assert lane.proc is None and lane.state == "created"


def test_windows_lane_refuses_editor_below_prefs_version_floor(lane, monkeypatch):
    monkeypatch.setattr(ul, "_windows_editor_version", lambda exe: (2021, 2, 19))
    monkeypatch.setattr(sys, "platform", "win32")

    with pytest.raises(ul.LaneError, match=r"EditorPrefs isolation requires Unity 2021\.3\.0 .*found 2021\.2\.19"):
        ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **kw: pytest.fail("spawned"))
    assert lane.proc is None and lane.state == "created"


def test_hub_snapshot_taken_at_start_editor(lane, monkeypatch):
    old_proj = b"C:/Unity Projeler/MainProj\x00"
    old_ws = b"C:/Unity Projeler/\x00"
    reg = _FakeRegistry({
        "LastUsedProjectPath_h1": old_proj,
        "kWorkspacePath_h2": old_ws,
    })
    monkeypatch.setattr(ul, "_registry", reg)

    ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: FakeProc())
    try:
        assert lane.hub_snapshot == {
            "LastUsedProjectPath_h1": old_proj,
            "kWorkspacePath_h2": old_ws,
        }
        # Mutating the store afterwards must not mutate the saved snapshot.
        reg.store["LastUsedProjectPath_h1"] = b"C:/Changed\x00"
        assert lane.hub_snapshot["LastUsedProjectPath_h1"] == old_proj
    finally:
        if lane.job is not None:
            lane.job.close()
            lane.job = None


def test_hub_wait_ready_restores_lane_values_and_leaves_unrelated_and_missing(lane, monkeypatch):
    old_proj = b"C:/Unity Projeler/MainProj\x00"
    old_base = b"C:/Unity Projeler/MainProj\x00"
    unrelated = b"C:/Unity Projeler/OtherProj\x00"
    lane_bytes = _lane_reg_bytes(lane.dir)
    reg = _FakeRegistry({
        "LastUsedProjectPath_h1": old_proj,
        "kProjectBasePath_h2": old_base,
    })
    monkeypatch.setattr(ul, "_registry", reg)

    ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: FakeProc())
    try:
        # Unity overwrote h1 to lane dir, h2 to an unrelated project, and added h9 not in snapshot.
        reg.store["LastUsedProjectPath_h1"] = lane_bytes
        reg.store["kProjectBasePath_h2"] = unrelated
        reg.store["LastUsedProjectPath_h9"] = lane_bytes

        want = ul.expected_instance_hash(lane.dir)
        ul.wait_ready(lane, lambda: [{"hash": want}], sleep=lambda s: None)

        assert lane.state == "ready"
        assert reg.store["LastUsedProjectPath_h1"] == old_proj
        assert reg.store["kProjectBasePath_h2"] == unrelated
        assert reg.store["LastUsedProjectPath_h9"] == lane_bytes
        assert reg.writes == [("LastUsedProjectPath_h1", old_proj)]
    finally:
        if lane.job is not None:
            lane.job.close()
            lane.job = None


def test_hub_stop_editor_restores_lane_values(lane, monkeypatch):
    old_proj = b"C:/Unity Projeler/MainProj\x00"
    reg = _FakeRegistry({"LastUsedProjectPath_h1": old_proj})
    monkeypatch.setattr(ul, "_registry", reg)

    ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: FakeProc())
    reg.store["LastUsedProjectPath_h1"] = _lane_reg_bytes(lane.dir)

    ul.stop_editor(lane, sleep=lambda s: None)

    assert lane.state == "stopped"
    assert reg.store["LastUsedProjectPath_h1"] == old_proj
    assert reg.writes == [("LastUsedProjectPath_h1", old_proj)]


def test_hub_kworkspace_parent_lanes_dir_is_restored(lane, monkeypatch):
    old_ws = b"C:/Unity Projeler/\x00"
    old_proj = b"C:/Unity Projeler/MainProj\x00"
    reg = _FakeRegistry({
        "kWorkspacePath_h1": old_ws,
        "LastUsedProjectPath_h2": old_proj,
    })
    monkeypatch.setattr(ul, "_registry", reg)

    ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: FakeProc())
    try:
        lanes_parent = os.path.dirname(os.path.abspath(lane.dir))
        reg.store["kWorkspacePath_h1"] = _lane_reg_bytes(lanes_parent, trailing_slash=True)
        # Non-kWorkspacePath_ pointing at parent lanes/ should NOT match.
        reg.store["LastUsedProjectPath_h2"] = _lane_reg_bytes(lanes_parent, trailing_slash=True)

        want = ul.expected_instance_hash(lane.dir)
        ul.wait_ready(lane, lambda: [{"hash": want}], sleep=lambda s: None)

        assert reg.store["kWorkspacePath_h1"] == old_ws
        assert reg.store["LastUsedProjectPath_h2"] == _lane_reg_bytes(lanes_parent, trailing_slash=True)
    finally:
        if lane.job is not None:
            lane.job.close()
            lane.job = None


def test_hub_restore_normalizes_case_and_slashes_and_ignores_sibling_prefix(lane):
    old = b"C:/Unity Projeler/Mine\x00"
    other_lane = _lane_reg_bytes(lane.dir + "-other")
    sibling_root = _lane_reg_bytes(os.path.dirname(lane.dir) + "-other/one")
    lane.hub_snapshot = {
        "LastUsedProjectPath_h1": old,
        "kProjectBasePath_h2": old,
        "LastUsedProjectPath_h3": old,
    }
    reg = _FakeRegistry({
        "LastUsedProjectPath_h1": _lane_reg_bytes(lane.dir, backslashes=True, upper=True),
        "kProjectBasePath_h2": sibling_root,
        "LastUsedProjectPath_h3": other_lane,
    })

    written = ul.restore_hub_values(lane, registry=reg)

    assert written == 2
    assert reg.store["LastUsedProjectPath_h1"] == old
    assert reg.store["LastUsedProjectPath_h3"] == old
    assert reg.store["kProjectBasePath_h2"] == sibling_root


def test_hub_restore_never_writes_back_another_lanes_path(lane):
    # The snapshot was taken while another lane's editor already pointed Unity at that lane.
    other_lane = os.path.join(os.path.dirname(lane.dir), "other")
    lane.hub_snapshot = {"LastUsedProjectPath_h1": _lane_reg_bytes(other_lane)}
    reg = _FakeRegistry({"LastUsedProjectPath_h1": _lane_reg_bytes(lane.dir)})

    assert ul.restore_hub_values(lane, registry=reg) == 0
    assert reg.writes == []


def test_hub_win_registry_noop_off_windows(monkeypatch):
    monkeypatch.setattr(ul.sys, "platform", "linux")
    reg = ul._WinRegistry()
    assert reg.read_all() == {}
    reg.write("LastUsedProjectPath_h1", b"C:/x\x00")


def test_hub_registry_errors_never_fail_start_wait_or_stop(lane, monkeypatch):
    class BrokenRegistry:
        def read_all(self):
            raise RuntimeError("boom read")

        def write(self, name, data):
            raise RuntimeError("boom write")

    monkeypatch.setattr(ul, "_registry", BrokenRegistry())
    ul.start_editor(lane, free_bytes=10 * GB, popen=lambda *a, **k: FakeProc())
    try:
        assert lane.hub_snapshot == {}
        lane.hub_snapshot = {"LastUsedProjectPath_h1": b"C:/Old\x00"}
        assert ul.restore_hub_values(lane, registry=BrokenRegistry()) == 0

        monkeypatch.setattr(ul, "restore_hub_values", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
        want = ul.expected_instance_hash(lane.dir)
        ul.wait_ready(lane, lambda: [{"hash": want}], sleep=lambda s: None)
        assert lane.state == "ready"
        ul.stop_editor(lane, sleep=lambda s: None)
        assert lane.state == "stopped"
    finally:
        if lane.job is not None:
            lane.job.close()
            lane.job = None


# ---------------------------------------------------------------- merge_lane

def _git_stdout(cwd, *args):
    return subprocess.run(
        ["git", "-C", cwd, *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_merge_lane_merges_commits_and_removes_lane_and_branch(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    rec = ul.create_lane(project, "one")
    new_file = os.path.join(rec.dir, "Assets", "added.txt")
    with open(new_file, "w", encoding="utf-8") as fh:
        fh.write("from lane\n")
    _run(rec.dir, "add", "Assets/added.txt")
    _run(rec.dir, "commit", "-q", "-m", "lane add")

    res = ul.merge_lane(project, rec)
    assert res["result"] == "merged"
    assert res["files"] == ["Assets/added.txt"]
    assert os.path.isfile(os.path.join(project, "Assets", "added.txt"))
    assert open(os.path.join(project, "Assets", "added.txt"), encoding="utf-8").read() == "from lane\n"
    assert not os.path.exists(rec.dir)
    assert _branches(project) == []
    assert rec.state == "removed"


def test_merge_lane_empty_removes_lane_without_merge_commit(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    rec = ul.create_lane(project, "empty")
    head_before = _git_stdout(project, "rev-parse", "HEAD")

    res = ul.merge_lane(project, rec)
    assert res["result"] == "empty"
    assert res["files"] == []
    assert _git_stdout(project, "rev-parse", "HEAD") == head_before
    assert not os.path.exists(rec.dir)
    assert _branches(project) == []


def test_merge_lane_discards_unity_noise_and_merges(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    lock_rel = os.path.join("Packages", "packages-lock.json")
    sg_rel = os.path.join("ProjectSettings", "ShaderGraphSettings.asset")
    os.makedirs(os.path.join(project, "Packages"), exist_ok=True)
    with open(os.path.join(project, lock_rel), "w", encoding="utf-8") as fh:
        fh.write('{"dependencies":{}}\n')
    with open(os.path.join(project, sg_rel), "w", encoding="utf-8") as fh:
        fh.write("orig: 1\n")
    _run(project, "add", lock_rel, sg_rel)
    _run(project, "commit", "-q", "-m", "track settings")

    rec = ul.create_lane(project, "noisy")
    with open(os.path.join(rec.dir, "Assets", "work.txt"), "w", encoding="utf-8") as fh:
        fh.write("helper work\n")
    _run(rec.dir, "add", "Assets/work.txt")
    _run(rec.dir, "commit", "-q", "-m", "helper work")

    # Simulate Unity dirtying tracked settings/lock files in the lane working tree.
    with open(os.path.join(rec.dir, sg_rel), "w", encoding="utf-8") as fh:
        fh.write("noise: 999\n")
    with open(os.path.join(rec.dir, lock_rel), "w", encoding="utf-8") as fh:
        fh.write('{"dependencies":{"noise":true}}\n')

    res = ul.merge_lane(project, rec)
    assert res["result"] == "merged"
    assert res["files"] == ["Assets/work.txt"]
    assert open(os.path.join(project, sg_rel), encoding="utf-8").read() == "orig: 1\n"
    assert open(os.path.join(project, lock_rel), encoding="utf-8").read() == '{"dependencies":{}}\n'
    assert not os.path.exists(rec.dir)


def test_merge_lane_refuses_uncommitted_helper_file_and_leaves_the_lane_untouched(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    sg_rel = os.path.join("ProjectSettings", "ShaderGraphSettings.asset")
    with open(os.path.join(project, sg_rel), "w", encoding="utf-8") as fh:
        fh.write("orig: 1\n")
    _run(project, "add", sg_rel)
    _run(project, "commit", "-q", "-m", "track sg")

    rec = ul.create_lane(project, "dirty")
    with open(os.path.join(rec.dir, "Assets", "committed.txt"), "w", encoding="utf-8") as fh:
        fh.write("committed\n")
    _run(rec.dir, "add", "Assets/committed.txt")
    _run(rec.dir, "commit", "-q", "-m", "committed")

    # Unity noise + uncommitted helper file.
    with open(os.path.join(rec.dir, sg_rel), "w", encoding="utf-8") as fh:
        fh.write("noise\n")
    with open(os.path.join(rec.dir, "Assets", "wip.txt"), "w", encoding="utf-8") as fh:
        fh.write("uncommitted\n")

    head_before = _git_stdout(project, "rev-parse", "HEAD")
    res = ul.merge_lane(project, rec)
    assert res["result"] == "refused"
    assert res["files"] == ["Assets/wip.txt"]
    assert _git_stdout(project, "rev-parse", "HEAD") == head_before
    assert not os.path.exists(os.path.join(project, "Assets", "committed.txt"))
    # A refused merge changes nothing in the lane: the noise stays, so does the helper file.
    assert open(os.path.join(rec.dir, sg_rel), encoding="utf-8").read() == "noise\n"
    assert os.path.isfile(os.path.join(rec.dir, "Assets", "wip.txt"))
    assert os.path.isdir(rec.dir)
    assert _branches(project) == ["gamachine/dirty"]


def test_merge_lane_conflict_aborts_cleanly_and_keeps_lane(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    rec = ul.create_lane(project, "conflict")
    with open(os.path.join(rec.dir, "Assets", "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("lane change\n")
    _run(rec.dir, "commit", "-qam", "lane edit")

    with open(os.path.join(project, "Assets", "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("main change\n")
    _run(project, "commit", "-qam", "main edit")
    head_before = _git_stdout(project, "rev-parse", "HEAD")

    res = ul.merge_lane(project, rec)
    assert res["result"] == "conflict"
    assert res["files"] == ["Assets/a.txt"]
    assert _git_stdout(project, "rev-parse", "HEAD") == head_before
    merge_head = subprocess.run(
        ["git", "-C", project, "rev-parse", "-q", "--verify", "MERGE_HEAD"],
        capture_output=True,
    )
    assert merge_head.returncode != 0
    assert _git_stdout(project, "status", "--porcelain") == ""
    assert open(os.path.join(project, "Assets", "a.txt"), encoding="utf-8").read() == "main change\n"
    assert os.path.isdir(rec.dir)
    assert _branches(project) == ["gamachine/conflict"]


def test_merge_lane_refuses_when_main_local_change_would_be_overwritten(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    rec = ul.create_lane(project, "overwrite")
    with open(os.path.join(rec.dir, "Assets", "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("lane edit\n")
    _run(rec.dir, "commit", "-qam", "lane edit")

    with open(os.path.join(project, "Assets", "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("uncommitted main edit\n")
    head_before = _git_stdout(project, "rev-parse", "HEAD")

    res = ul.merge_lane(project, rec)
    assert res["result"] == "refused" and res["kind"] == "main_dirty"
    assert res["files"] == ["Assets/a.txt"]
    assert _git_stdout(project, "rev-parse", "HEAD") == head_before
    assert open(os.path.join(project, "Assets", "a.txt"), encoding="utf-8").read() == "uncommitted main edit\n"
    assert os.path.isdir(rec.dir)
    assert _branches(project) == ["gamachine/overwrite"]


def test_merge_lane_refuses_when_editor_still_running(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    rec = ul.create_lane(project, "running")
    rec.proc = FakeProc(rc=None)
    res = ul.merge_lane(project, rec)
    assert res["result"] == "refused"
    assert "editörü hâlâ açık" in res["message"]
    assert os.path.isdir(rec.dir)


def test_yaml_merge_exe_and_git_driver_options(project, tmp_path, monkeypatch):
    # Verify _yaml_merge_exe resolution against fake Unity layout.
    hub = tmp_path / "hub"
    unity_exe = ul._exe_under(str(hub), "6000.1.2f1")
    os.makedirs(os.path.dirname(unity_exe), exist_ok=True)
    open(unity_exe, "w").close()
    monkeypatch.setattr(ul, "_hub_roots", lambda: [str(hub)])
    assert ul._yaml_merge_exe(project) is None

    if sys.platform == "darwin":
        yaml_path = os.path.join(os.path.dirname(os.path.dirname(unity_exe)), "Tools", "UnityYAMLMerge")
    elif sys.platform == "win32":
        yaml_path = os.path.join(os.path.dirname(unity_exe), "Data", "Tools", "UnityYAMLMerge.exe")
    else:
        yaml_path = os.path.join(os.path.dirname(unity_exe), "Data", "Tools", "UnityYAMLMerge")
    os.makedirs(os.path.dirname(yaml_path), exist_ok=True)
    open(yaml_path, "w").close()
    assert ul._yaml_merge_exe(project) == yaml_path

    # Now record _git calls during merge_lane when _yaml_merge_exe returns a fake path.
    rec = ul.create_lane(project, "yaml")
    fake_yaml = r"C:\FakeUnity\UnityYAMLMerge.exe"
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: fake_yaml)

    seen_calls = []
    seen_attrs = {}
    orig_git = ul._git

    def spy_git(cwd, *args, timeout=ul._GIT_TIMEOUT_S, **_kw):
        seen_calls.append((cwd, args, timeout))
        for arg in args:
            if isinstance(arg, str) and arg.startswith("core.attributesFile="):
                attr_file = arg.split("=", 1)[1]
                seen_attrs["path"] = attr_file
                seen_attrs["exists_during_call"] = os.path.isfile(attr_file)
                seen_attrs["content"] = open(attr_file, encoding="utf-8").read()
        if "merge" in args and "--no-ff" in args:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args == ("rev-list", "--count", f"HEAD..{rec.branch}"):
            return subprocess.CompletedProcess(args, 0, "1\n", "")
        if args == ("diff", "--name-only", "HEAD^1", "HEAD"):
            return subprocess.CompletedProcess(args, 0, "Assets/Test.unity\n", "")
        return orig_git(cwd, *args, timeout=timeout)

    monkeypatch.setattr(ul, "_git", spy_git)
    res = ul.merge_lane(project, rec, timeout_s=123)
    assert res["result"] == "merged"
    assert res["files"] == ["Assets/Test.unity"]

    merge_call = [c for c in seen_calls if "merge" in c[1] and "--no-ff" in c[1]][0]
    cwd, args, timeout = merge_call
    assert cwd == project and timeout == 123
    assert "merge.unityyamlmerge.name=Unity SmartMerge" in args
    assert f'merge.unityyamlmerge.driver="{fake_yaml}" merge -h -p --force %O %B %A %A' in args
    assert "merge.unityyamlmerge.recursive=binary" in args
    assert seen_attrs["exists_during_call"] is True
    for ext in ("*.unity", "*.prefab", "*.asset", "*.mat", "*.controller",
                "*.anim", "*.overrideController", "*.physicMaterial", "*.playable"):
        assert f"{ext} merge=unityyamlmerge" in seen_attrs["content"]
    # Temp attributes file is cleaned up in finally.
    assert not os.path.exists(seen_attrs["path"])


def _lp(path):
    p = os.path.abspath(path)
    if sys.platform == "win32" and not p.startswith("\\\\?\\"):
        return "\\\\?\\" + p
    return p


def test_remove_lane_falls_back_to_rmtree_and_prunes_on_worktree_remove_failure(project, monkeypatch):
    rec = ul.create_lane(project, "fallback")
    ro_file = os.path.join(rec.dir, "Assets", "readonly.txt")
    with open(ro_file, "w", encoding="utf-8") as fh:
        fh.write("locked attr\n")
    os.chmod(ro_file, stat.S_IREAD)

    orig_git = ul._git
    calls = []
    failed_once = [False]

    def fake_git(cwd, *args, timeout=ul._GIT_TIMEOUT_S):
        calls.append(args)
        if not failed_once[0] and "worktree" in args and "remove" in args:
            failed_once[0] = True
            return subprocess.CompletedProcess(args, 1, "", "error: failed to delete: Filename too long")
        return orig_git(cwd, *args, timeout=timeout)

    monkeypatch.setattr(ul, "_git", fake_git)
    ul.remove_lane(project, rec, delete_branch=True)

    assert failed_once[0]
    assert not os.path.exists(rec.dir)
    assert rec.state == "removed"
    assert _branches(project) == []
    assert any("worktree" in a and "prune" in a for a in calls)


def test_remove_lane_handles_real_deep_path_over_260_chars(project):
    rec = ul.create_lane(project, "deep")
    deep_dir = os.path.join(rec.dir, "Library", *[f"segment_padding_{i:02d}_long" for i in range(12)])
    deep_file = os.path.join(deep_dir, "artifact.bin")
    assert len(os.path.abspath(deep_file)) > 260
    try:
        os.makedirs(_lp(deep_dir), exist_ok=True)
        with open(_lp(deep_file), "w", encoding="utf-8") as fh:
            fh.write("x")
    except OSError as exc:
        pytest.skip(f"OS could not create >260-char path: {exc}")

    ul.remove_lane(project, rec, delete_branch=True)

    assert not os.path.exists(_lp(rec.dir))
    assert rec.state == "removed"
    assert _branches(project) == []


def test_remove_lane_fallback_refuses_escape_on_recheck(project, tmp_path, monkeypatch):
    rec = ul.create_lane(project, "escape")
    outside = tmp_path / "outside_target"
    outside.mkdir()
    (outside / "keep.txt").write_text("k")

    orig_git = ul._git
    orig_realpath = ul.os.path.realpath
    dir_checks = [0]
    rmtree_calls = []

    def fake_git(cwd, *args, timeout=ul._GIT_TIMEOUT_S):
        if "worktree" in args and "remove" in args:
            return subprocess.CompletedProcess(args, 1, "", "mock remove failure")
        return orig_git(cwd, *args, timeout=timeout)

    def fake_realpath(p):
        if os.path.normcase(os.path.abspath(p)) == os.path.normcase(os.path.abspath(rec.dir)):
            dir_checks[0] += 1
            if dir_checks[0] >= 2:
                return str(outside)
        return orig_realpath(p)

    monkeypatch.setattr(ul, "_git", fake_git)
    monkeypatch.setattr(ul.os.path, "realpath", fake_realpath)
    monkeypatch.setattr(ul.shutil, "rmtree", lambda *a, **kw: rmtree_calls.append(a))

    with pytest.raises(ul.LaneError):
        ul.remove_lane(project, rec)

    assert dir_checks[0] >= 2
    assert rmtree_calls == []
    assert (outside / "keep.txt").exists()
    assert os.path.isdir(rec.dir)


def test_merge_lane_returns_merged_and_empty_with_cleanup_error_when_remove_fails(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    rec = ul.create_lane(project, "keep")
    with open(os.path.join(rec.dir, "Assets", "added.txt"), "w", encoding="utf-8") as fh:
        fh.write("from lane\n")
    _run(rec.dir, "add", "Assets/added.txt")
    _run(rec.dir, "commit", "-q", "-m", "lane add")

    monkeypatch.setattr(
        ul, "remove_lane",
        lambda *_a, **_kw: (_ for _ in ()).throw(ul.LaneError("Şerit silinemedi: dosya kilitli")),
    )
    res = ul.merge_lane(project, rec)
    assert res["result"] == "merged"
    assert res["files"] == ["Assets/added.txt"]
    assert res["cleanup_error"] == f"Şerit silinemedi: dosya kilitli (folder: {rec.dir})"
    assert os.path.isfile(os.path.join(project, "Assets", "added.txt"))
    assert "Merge Unity lane keep" in _git_stdout(project, "log", "-1", "--pretty=%s")

    rec_empty = ul.create_lane(project, "empty-keep")
    res_empty = ul.merge_lane(project, rec_empty)
    assert res_empty["result"] == "empty"
    assert res_empty["files"] == []
    assert res_empty["cleanup_error"] == f"Şerit silinemedi: dosya kilitli (folder: {rec_empty.dir})"


def test_merge_lane_discards_untracked_settings_and_non_asset_noise_but_refuses_assets(project, monkeypatch):
    monkeypatch.setattr(ul, "_yaml_merge_exe", lambda _p: None)
    old_rel = os.path.join("ProjectSettings", "Old.asset")
    with open(os.path.join(project, old_rel), "w", encoding="utf-8") as fh:
        fh.write("old: 1\n")
    _run(project, "add", old_rel)
    _run(project, "commit", "-q", "-m", "add old project settings")

    rec = ul.create_lane(project, "noise")
    with open(os.path.join(rec.dir, "Assets", "work.txt"), "w", encoding="utf-8") as fh:
        fh.write("work\n")
    _run(rec.dir, "add", "Assets/work.txt")
    _run(rec.dir, "commit", "-q", "-m", "lane work")

    with open(os.path.join(rec.dir, "ProjectSettings", "New.asset"), "w", encoding="utf-8") as fh:
        fh.write("new: 1\n")
    os.remove(os.path.join(rec.dir, old_rel))
    os.makedirs(os.path.join(rec.dir, "Temp", "Caches"), exist_ok=True)
    with open(os.path.join(rec.dir, "Temp", "Caches", "x"), "w", encoding="utf-8") as fh:
        fh.write("cache\n")

    res = ul.merge_lane(project, rec)
    assert res["result"] == "merged"
    assert res["files"] == ["Assets/work.txt"]
    assert not os.path.exists(os.path.join(project, "ProjectSettings", "New.asset"))
    assert os.path.isfile(os.path.join(project, old_rel))
    assert not os.path.exists(os.path.join(project, "Temp"))
    assert not os.path.exists(rec.dir)

    rec2 = ul.create_lane(project, "asset-dirty")
    with open(os.path.join(rec2.dir, "ProjectSettings", "New.asset"), "w", encoding="utf-8") as fh:
        fh.write("new: 1\n")
    os.makedirs(os.path.join(rec2.dir, "Temp", "Caches"), exist_ok=True)
    with open(os.path.join(rec2.dir, "Temp", "Caches", "x"), "w", encoding="utf-8") as fh:
        fh.write("cache\n")
    with open(os.path.join(rec2.dir, "Assets", "Untitled.asset"), "w", encoding="utf-8") as fh:
        fh.write("untracked asset\n")

    res2 = ul.merge_lane(project, rec2)
    assert res2["result"] == "refused"
    assert res2["files"] == ["Assets/Untitled.asset"]
    # a refusal changes nothing in the lane: the noise stays until a merge really happens
    assert os.path.isfile(os.path.join(rec2.dir, "ProjectSettings", "New.asset"))
    assert os.path.isfile(os.path.join(rec2.dir, "Temp", "Caches", "x"))
    assert os.path.isfile(os.path.join(rec2.dir, "Assets", "Untitled.asset"))
