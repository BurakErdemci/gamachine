"""Tests for focus_nudge utility — should_nudge() logic and nudge_unity_focus() gating."""

import asyncio
import time
from unittest.mock import patch, AsyncMock

import pytest

from utils.focus_nudge import (
    should_nudge,
    reset_nudge_backoff,
    nudge_unity_focus,
    _is_available,
    _windows_user_active,
)


class TestShouldNudge:
    """Tests for should_nudge() decision logic."""

    @pytest.fixture(autouse=True)
    def idle_user(self):
        with patch("utils.focus_nudge._windows_user_active", return_value=False):
            yield

    def test_returns_false_when_not_running(self):
        assert should_nudge(status="succeeded", editor_is_focused=False, last_update_unix_ms=0, current_time_ms=99999) is False

    def test_returns_false_when_focused(self):
        assert should_nudge(status="running", editor_is_focused=True, last_update_unix_ms=0, current_time_ms=99999) is False

    def test_returns_true_when_stalled_and_unfocused(self):
        now_ms = int(time.time() * 1000)
        stale_ms = now_ms - 5000  # 5s ago
        assert should_nudge(status="running", editor_is_focused=False, last_update_unix_ms=stale_ms, current_time_ms=now_ms) is True

    def test_returns_false_when_recently_updated(self):
        now_ms = int(time.time() * 1000)
        recent_ms = now_ms - 1000  # 1s ago (within 3s threshold)
        assert should_nudge(status="running", editor_is_focused=False, last_update_unix_ms=recent_ms, current_time_ms=now_ms) is False

    def test_returns_true_when_no_updates_yet(self):
        """No last_update_unix_ms means tests might be stuck at start."""
        assert should_nudge(status="running", editor_is_focused=False, last_update_unix_ms=None) is True

    def test_custom_stall_threshold(self):
        now_ms = int(time.time() * 1000)
        stale_ms = now_ms - 2000  # 2s ago
        # Default threshold (3s) — not stale yet
        assert should_nudge(status="running", editor_is_focused=False, last_update_unix_ms=stale_ms, current_time_ms=now_ms) is False
        # Custom threshold (1s) — stale
        assert should_nudge(status="running", editor_is_focused=False, last_update_unix_ms=stale_ms, current_time_ms=now_ms, stall_threshold_ms=1000) is True

    def test_returns_false_for_failed_status(self):
        assert should_nudge(status="failed", editor_is_focused=False, last_update_unix_ms=0, current_time_ms=99999) is False

    def test_returns_false_for_cancelled_status(self):
        assert should_nudge(status="cancelled", editor_is_focused=False, last_update_unix_ms=0, current_time_ms=99999) is False


def _window_owner(handle, pid):
    # The editor's main window and progress dialog belong to the same process.
    pid._obj.value = 10 if handle.value in (101, 404) else handle.value
    return 1


class TestWindowsInput:
    @pytest.mark.parametrize(
        ("success", "last", "now", "active"),
        [(True, 123, 200, True), (True, 0xFFFFFFF0, 100, True),
         (True, 500, 60499, True), (True, 500, 60500, False), (False, 0, 100000, True)],
    )
    def test_input_age_including_tick_rollover_and_api_failure(self, success, last, now, active):
        def read_input(pointer):
            pointer._obj.dwTime = last
            return success

        with patch("ctypes.windll", create=True) as api:
            api.user32.GetLastInputInfo.side_effect = read_input
            api.kernel32.GetTickCount.return_value = now
            assert _windows_user_active() is active

    @pytest.mark.parametrize("updated", [0, None])
    def test_typing_blocks_even_stalled_jobs(self, updated):
        with patch("utils.focus_nudge.platform.system", return_value="Windows"), \
             patch("utils.focus_nudge._windows_user_active", return_value=True):
            assert not should_nudge("running", False, updated, current_time_ms=99999)

    @pytest.mark.asyncio
    async def test_forced_nudge_checks_input_again_before_switching(self):
        with patch("utils.focus_nudge.platform.system", return_value="Windows"), \
             patch("utils.focus_nudge._is_available", return_value=True), \
             patch("utils.focus_nudge._windows_user_active", return_value=True), \
             patch("utils.focus_nudge._get_frontmost_app") as frontmost:
            assert not await nudge_unity_focus(force=True)
            frontmost.assert_not_called()

    @pytest.mark.asyncio
    async def test_typing_during_nudge_returns_to_original_window(self):
        with patch("utils.focus_nudge.platform.system", return_value="Windows"), \
             patch("utils.focus_nudge._is_available", return_value=True), \
             patch("utils.focus_nudge._windows_user_active", return_value=False) as active, \
             patch("utils.focus_nudge.asyncio.sleep", new_callable=AsyncMock) as sleep, \
             patch("subprocess.CREATE_NO_WINDOW", 0, create=True), \
             patch("subprocess.run") as run, patch("ctypes.windll", create=True) as api:
            api.user32.GetForegroundWindow.return_value = 202
            api.user32.IsIconic.return_value = False
            api.user32.GetWindowThreadProcessId.side_effect = _window_owner
            run.return_value.returncode = 0
            run.return_value.stdout = "101"

            def start_typing(_duration):
                api.user32.GetForegroundWindow.return_value = 101
                active.return_value = True

            sleep.side_effect = start_typing
            assert await nudge_unity_focus(focus_duration_s=10, force=True)
            assert [c.args[0].value for c in api.user32.SetForegroundWindow.call_args_list] == [101, 202]
            assert sum(c.args[0] for c in sleep.await_args_list) < 1

    @pytest.mark.asyncio
    async def test_input_during_unity_lookup_prevents_activation(self):
        with patch("utils.focus_nudge.platform.system", return_value="Windows"), \
             patch("utils.focus_nudge._is_available", return_value=True), \
             patch("utils.focus_nudge._windows_user_active", side_effect=[False, True]), \
             patch("subprocess.CREATE_NO_WINDOW", 0, create=True), \
             patch("subprocess.run") as run, patch("ctypes.windll", create=True) as api:
            api.user32.GetForegroundWindow.return_value = 202
            run.return_value.returncode = 0
            run.return_value.stdout = "101"
            api.user32.GetWindowThreadProcessId.side_effect = _window_owner
            assert not await nudge_unity_focus(force=True)
            run.assert_called_once()
            api.user32.ShowWindow.assert_not_called()
            api.user32.SetForegroundWindow.assert_not_called()

    @pytest.fixture
    def windows(self):
        with patch("utils.focus_nudge.platform.system", return_value="Windows"), \
             patch("utils.focus_nudge._is_available", return_value=True), \
             patch("utils.focus_nudge._windows_user_active", return_value=False), \
             patch("subprocess.CREATE_NO_WINDOW", 0, create=True), \
             patch("subprocess.run") as run, patch("ctypes.windll", create=True) as api:
            user = api.user32
            user.GetForegroundWindow.return_value = 202
            user.IsIconic.return_value = False
            user.GetWindowThreadProcessId.side_effect = _window_owner
            run.return_value.returncode = 0
            run.return_value.stdout = "101"

            def activate(handle):
                user.GetForegroundWindow.return_value = handle.value
                return True

            user.SetForegroundWindow.side_effect = activate
            yield user, run

    @pytest.mark.asyncio
    async def test_unity_dialog_still_returns_focus(self, windows):
        user, _ = windows

        async def show_dialog(_duration):
            user.GetForegroundWindow.return_value = 404

        with patch("utils.focus_nudge.asyncio.sleep", side_effect=show_dialog):
            assert await nudge_unity_focus(focus_duration_s=0.1, force=True)
        assert [c.args[0].value for c in user.SetForegroundWindow.call_args_list] == [101, 202]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("front", "title"), [
        (202, "Unity-Architect-AI-main - Visual Studio Code"),
        (101, "Game - Unity"),
    ])
    async def test_only_project_window_skips_activation(self, windows, front, title):
        user, run = windows
        user.GetForegroundWindow.return_value = front
        user.GetWindowTextW.side_effect = lambda hwnd, buffer, size: setattr(buffer, "value", title)
        run.return_value.stdout = '101\tUnity.exe -projectPath "C:/Work/Game"'
        raised = await nudge_unity_focus(focus_duration_s=0.01, force=True, unity_project_path="C:/Work/Game")
        run.assert_called_once()
        assert raised == (front != 101)
        assert [c.args[0].value for c in user.SetForegroundWindow.call_args_list] == ([] if front == 101 else [101, 202])

    @pytest.mark.asyncio
    async def test_third_window_keeps_focus(self, windows):
        user, _ = windows

        async def switch_to_third(_duration):
            user.GetForegroundWindow.return_value = 303

        with patch("utils.focus_nudge.asyncio.sleep", side_effect=switch_to_third):
            assert await nudge_unity_focus(focus_duration_s=0.1, force=True)
        assert [c.args[0].value for c in user.SetForegroundWindow.call_args_list] == [101]
        assert user.GetForegroundWindow() == 303

    @pytest.mark.asyncio
    async def test_cancellation_returns_focus(self, windows):
        user, _ = windows
        task = asyncio.create_task(nudge_unity_focus(focus_duration_s=10, force=True))
        await asyncio.sleep(0)
        assert user.GetForegroundWindow() == 101
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert [c.args[0].value for c in user.SetForegroundWindow.call_args_list] == [101, 202]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("project", "expected"), [
        ("c:/work/game one/", 102),
        ("D:\\Work\\OTHER\\", 103),
        ("C:/work/game", None),
        ("C:/work/absent", None),
    ])
    async def test_only_matching_project_can_be_raised(self, windows, project, expected):
        user, run = windows
        run.return_value.stdout = (
            '101\tUnity.exe -projectPath "C:\\Work\\Game One Copy" -logFile "C:/work/absent"\n'
            '0\tUnity.exe -projectPath "C:/Work/Game One" -batchmode\n'
            '102\t"C:\\Editor\\Unity.exe" -PROJECTPATH "C:\\Work\\Game One" -debug\n'
            '103\tUnity.exe -projectPath d:/work/Other/ -debug\n'
        )
        result = await nudge_unity_focus(focus_duration_s=0.01, force=True, unity_project_path=project)
        assert result is (expected is not None)
        calls = [c.args[0].value for c in user.SetForegroundWindow.call_args_list]
        assert calls == ([] if expected is None else [expected, 202])
        if expected is None:
            user.ShowWindow.assert_not_called()

    @pytest.mark.parametrize("system", ["Windows", "Darwin", "Linux"])
    def test_only_windows_playmode_uses_background_frames_when_idle(self, system):
        with patch("utils.focus_nudge.platform.system", return_value=system), \
             patch("utils.focus_nudge._windows_user_active", return_value=False):
            assert should_nudge("running", False, None, mode="PlayMode") == (system != "Windows")
            assert should_nudge("running", False, None, mode="EditMode")


class TestResetNudgeBackoff:
    """Tests for reset_nudge_backoff() state management."""

    def test_resets_consecutive_nudges(self):
        import utils.focus_nudge as fn
        fn._consecutive_nudges = 5
        reset_nudge_backoff()
        assert fn._consecutive_nudges == 0

    def test_updates_last_progress_time(self):
        import utils.focus_nudge as fn
        old_time = fn._last_progress_time
        reset_nudge_backoff()
        assert fn._last_progress_time >= old_time


class TestNudgeUnityFocus:
    """Tests for nudge_unity_focus() gating logic."""

    @pytest.fixture(autouse=True)
    def idle_user(self):
        with patch("utils.focus_nudge._windows_user_active", return_value=False):
            yield

    @pytest.mark.asyncio
    async def test_skips_when_not_available(self):
        with patch("utils.focus_nudge._is_available", return_value=False):
            result = await nudge_unity_focus(force=True)
            assert result is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("system", ["Darwin", "Linux"])
    async def test_skips_when_unity_already_focused(self, system):
        from utils.focus_nudge import _FrontmostAppInfo
        with patch("utils.focus_nudge.platform.system", return_value=system), \
             patch("utils.focus_nudge._is_available", return_value=True), \
             patch("utils.focus_nudge._get_frontmost_app", return_value=_FrontmostAppInfo(name="Unity")):
            result = await nudge_unity_focus(force=True)
            assert result is False

    @pytest.mark.asyncio
    async def test_skips_when_frontmost_app_unknown(self):
        with patch("utils.focus_nudge._is_available", return_value=True), \
             patch("utils.focus_nudge._get_frontmost_app", return_value=None):
            result = await nudge_unity_focus(force=True)
            assert result is False

    @pytest.mark.asyncio
    async def test_rate_limited_by_backoff(self):
        import utils.focus_nudge as fn
        from utils.focus_nudge import _FrontmostAppInfo
        # Simulate a very recent nudge
        fn._last_nudge_time = time.monotonic()
        fn._consecutive_nudges = 0
        with patch("utils.focus_nudge._is_available", return_value=True), \
             patch("utils.focus_nudge._get_frontmost_app", return_value=_FrontmostAppInfo(name="Terminal")):
            result = await nudge_unity_focus(force=False)
            assert result is False
