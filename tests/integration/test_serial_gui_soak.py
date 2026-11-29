"""The GUI pipeline is exercised in its own Qt process with isolated settings."""

import json
import subprocess
import sys
from pathlib import Path


def test_serial_gui_protocol_smoke(tmp_path):
    repository = Path(__file__).resolve().parents[2]
    output = tmp_path / "gui-soak.json"
    result = subprocess.run(
        [
            sys.executable,
            "benchmarks/serial_gui_soak.py",
            "--seconds",
            "0.2",
            "--output",
            str(output),
            "--heartbeat",
            str(tmp_path / "live.json"),
        ],
        cwd=repository,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(output.read_text("utf-8"))
    assert report["passed"]
    assert not report["hardware"]
    assert not report["is_full_60_minute_run"]
    assert report["pacing_elapsed_seconds"] >= 0.2
    assert report["planned_frames"] == report["parsed_frames"] == 72
    assert report["queued_bytes"] == report["raw_recording_bytes"] == 2304
    assert report["callback_verified"]
    assert report["raw_recording_verified"]
    assert report["gui_forwarding_verified"]
    assert report["protocol_verified"]
    assert report["sequence_gaps"] == report["live_backlog_dropped_bytes"] == 0
    assert set(report["source_class_sha256"]) == {"SerialService", "SerialPage", "ProtocolPage"}


def test_soak_invalid_duration_leaves_no_report(tmp_path):
    output = tmp_path / "invalid.json"
    result = subprocess.run(
        [
            sys.executable,
            "benchmarks/serial_gui_soak.py",
            "--seconds",
            "0",
            "--output",
            str(output),
            "--heartbeat",
            str(tmp_path / "invalid-live.json"),
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 2
    assert "Duration" in result.stderr
    assert not output.exists()
