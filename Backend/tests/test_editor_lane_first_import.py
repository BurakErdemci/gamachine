"""The lane's log and process control the wait without a real editor or wall-clock delay."""
from pathlib import Path
from unittest.mock import Mock

import pytest

import unity_lanes as ul


@pytest.fixture
def editor(tmp_path, monkeypatch):
    record = ul.LaneRecord("import", str(tmp_path), "gamachine/import", proc=Mock(), state="starting")
    record.proc.poll.return_value = None
    log = Path(ul.lane_log_path(record.dir))
    log.parent.mkdir()
    monkeypatch.setattr(ul, "restore_hub_values", Mock())
    return record, log


def test_import_and_probe_can_progress_past_fifteen_minutes(editor):
    record, log = editor
    now = 0
    instance = {"hash": ul.expected_instance_hash(record.dir)}

    def advance(seconds):
        nonlocal now
        now += seconds
        assert now <= 2400
        with log.open("a") as stream:
            stream.write(f"Importing asset at {now}\n")

    ul.wait_ready(record, lambda: [instance] if now >= 1200 else [], timeout_s=900,
                  poll_s=300, sleep=advance, clock=lambda: now, probe=lambda _: now >= 2400)
    assert record.state == "ready" and now == 2400


def test_quiet_period_starts_at_last_progress(editor):
    record, log = editor
    now = 0

    def advance(seconds):
        nonlocal now
        now += seconds
        assert now <= 1000
        if now == 400:
            log.write_text("Importing large model")

    with pytest.raises(ul.LaneError, match="Importing large model"):
        ul.wait_ready(record, lambda: [], timeout_s=600, poll_s=100, sleep=advance, clock=lambda: now)
    assert record.state == "failed" and now == 1000


def test_process_exit_wins_over_log_growth(editor):
    record, log = editor

    def exit_editor(_):
        log.write_text("Importing")
        record.proc.poll.return_value = 42

    with pytest.raises(ul.LaneError, match="42"):
        ul.wait_ready(record, lambda: [], sleep=exit_editor, clock=lambda: 0)
    assert record.state == "failed"


def test_discovery_alone_gives_the_probe_a_fresh_quiet_period(editor):
    record, _ = editor
    instance = {"hash": ul.expected_instance_hash(record.dir)}
    now = 0

    def advance(seconds):
        nonlocal now
        now += seconds
        assert now <= 1200

    ul.wait_ready(record, lambda: [instance] if now >= 800 else [], timeout_s=900,
                  poll_s=100, sleep=advance, clock=lambda: now, probe=lambda _: now == 1200)
    assert record.state == "ready" and now == 1200


@pytest.mark.parametrize("event", ["exit", "stop", "replace"])
@pytest.mark.parametrize("during_probe", [False, True])
def test_late_success_requires_the_same_live_editor(editor, event, during_probe):
    record, _ = editor
    instance = {"hash": ul.expected_instance_hash(record.dir)}

    def change_editor(*_):
        if event == "exit":
            record.proc.poll.return_value = 42
        elif event == "stop":
            record.proc = None
            record.state = "stopped"
        else:
            record.proc = Mock()
            record.proc.poll.return_value = None
        return True if during_probe else [instance]

    with pytest.raises(ul.LaneError):
        ul.wait_ready(record, (lambda: [instance]) if during_probe else change_editor,
                      probe=change_editor if during_probe else None)
    assert record.state == {"exit": "failed", "stop": "stopped", "replace": "starting"}[event]
