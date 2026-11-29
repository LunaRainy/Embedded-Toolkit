import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "soak_support", Path(__file__).resolve().parents[2] / "benchmarks/soak_support.py"
)
support = importlib.util.module_from_spec(spec)
spec.loader.exec_module(support)


def test_power_request_never_turns_on_display_and_always_releases():
    calls = []

    def setter(flags):
        calls.append(flags)
        return 0x80000000

    with pytest.raises(ValueError):
        with support.AwakeGuard(setter, "win32") as guard:
            assert guard.status["active"]
            raise ValueError("test operation failed")
    assert calls == [0x80000001, 0x80000000]
    assert guard.status["released"]
    assert not guard.status["display_required"]
    with pytest.raises(OSError, match="refusing"):
        with support.AwakeGuard(lambda flags: 0, "win32"):
            pytest.fail("An unsuccessful awake request must not begin the Windows test")
    with support.AwakeGuard(platform_name="linux") as unavailable:
        assert unavailable.status["api"] == "unavailable"


def test_gap_detection_distinguishes_sleep_and_blocks_catch_up():
    values = iter([0, 0.02, 5503.02, 5503.02])
    working = iter([0, 0.02, 0.04])
    monitor = support.SchedulingMonitor(
        clock=lambda: next(values), awake_clock=lambda: next(working)
    )
    monitor.tick("writer", 0.02)
    monitor.tick("writer", 0.02)
    monitor.tick("writer", 0.02)
    report = monitor.report()
    assert report["gap_count"] == 1
    assert report["gaps"][0]["estimated_system_sleep_seconds"] == pytest.approx(5502.98)
    with pytest.raises(support.SchedulingGapError, match="no catch-up"):
        monitor.check_deadline(0.04)


def test_lateness_fails_without_resetting_clock_or_skipping_bytes():
    monitor = support.SchedulingMonitor(clock=lambda: 100.0, awake_clock=lambda: 100.0)
    with pytest.raises(support.SchedulingGapError, match="writer_deadline"):
        monitor.check_deadline(90.0)
    assert monitor.report()["gaps"][0]["lateness_seconds"] == 10
    with pytest.raises(ValueError):
        support.SchedulingMonitor(max_gap=0)


def test_heartbeat_is_atomic_and_contains_process_identity(tmp_path):
    path = tmp_path / "live.json"
    heartbeat = support.HeartbeatFile(path, "gui", "start")
    heartbeat.write({"running": True, "rx_bytes": 32})
    first = json.loads(path.read_text())
    assert first["pid"] > 0
    assert first["started_utc"] == "start"
    heartbeat.write({"running": False, "passed": False})
    final = json.loads(path.read_text())
    assert final["running"] is False
    assert final["passed"] is False
    assert not list(tmp_path.glob(".live.json.*"))
