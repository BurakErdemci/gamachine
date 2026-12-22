"""Motion diagnostics in compact play_run replies."""
from services.tools.play_run import _result


def test_compact_run_retains_motion_clock_and_fault_capture():
    fault = {"number": 1, "kind": "pop", "object": "/Crate", "frame": 30, "t": 0.5}
    capture = {"why": "fault", "fault": 1, "path": "crate.png"}
    motion = {"camera": "Main Camera", "actor": None, "figures": 0, "bodies": 1, "frames": 60}
    clock = {"median": 5.0, "slowest_1_percent": 10.0, "source": "frame_timing_cpu"}
    response = {"data": {"results": [{
        "motion": motion, "motion_faults": [fault], "frame_ms": clock,
        "trust": False, "trust_reason": "Too few frames.", "captures": [capture],
    }]}}
    row = _result(response, False)["data"]["results"][0]
    assert row["motion"] == motion
    assert row["motion_faults"] == [fault]
    assert row["frame_ms"] == clock
    assert row["trust"] is False
    assert row["captures"] == [capture]


def test_compact_batch_keeps_merged_fault_seed_membership():
    merged = [{"kind": "pop", "object": "/Crate", "count": 4, "seeds": [3, 7]}]
    response = {"data": {"summary": {"motion_faults": merged}, "results": [
        {"seed": 3, "motion_faults": []},
        {"seed": 7, "motion_faults": []},
    ]}}
    data = _result(response, False)["data"]
    assert data["summary"]["motion_faults"] == merged
    assert all("motion_faults" not in row for row in data["results"])
