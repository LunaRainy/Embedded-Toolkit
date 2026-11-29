import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path


def test_service_soak_smoke_with_isolated_live_file(tmp_path):
    repository = Path(__file__).resolve().parents[2]
    output = tmp_path / "service.json"
    live = tmp_path / "live.json"
    result = subprocess.run(
        [
            sys.executable,
            "benchmarks/serial_soak.py",
            "--seconds",
            "0.2",
            "--output",
            str(output),
            "--heartbeat",
            str(live),
        ],
        cwd=repository,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(output.read_text())
    heartbeat = json.loads(live.read_text())
    assert report["passed"]
    assert report["queued_bytes"] == report["received_bytes"] == 2304
    assert report["scheduling"]["gap_count"] == 0
    assert not report["power_guard"]["display_required"]
    if sys.platform == "win32":
        assert report["power_guard"]["released"]
    assert heartbeat["running"] is False
    assert heartbeat["requested_seconds"] == 0.2
    assert heartbeat["is_full_60_minute_run"] is False


def test_major_pacing_gap_fails_before_queue_catch_up(monkeypatch, tmp_path):
    benchmarks = Path(__file__).resolve().parents[2] / "benchmarks"
    monkeypatch.syspath_prepend(str(benchmarks))
    spec = importlib.util.spec_from_file_location(
        "service_soak_under_test", benchmarks / "serial_soak.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monitor = module.SchedulingMonitor(
        clock=lambda: time.perf_counter() + 10, awake_clock=lambda: time.perf_counter()
    )
    monkeypatch.setattr(module, "SchedulingMonitor", lambda: monitor)
    report = module.run_soak(0.2, 115200, heartbeat_path=tmp_path / "injected-live.json")
    assert not report["passed"]
    assert not report["is_full_60_minute_run"]
    assert not report["pacing_completed"]
    assert report["scheduling"]["gap_count"] >= 1
    assert report["queued_bytes"] == 0
    assert any("SchedulingGapError" in error for error in report["errors"])
    assert not any("Full:" in error for error in report["errors"])
