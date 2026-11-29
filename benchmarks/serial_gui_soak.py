"""Real-time serial → GUI → protocol soak using generated offline loopback frames.

python benchmarks/serial_gui_soak.py --seconds 3600 --baudrate 115200

This runs the actual MainWindow and its serial/protocol workspaces in an isolated
offscreen Qt process. All generated settings and RX data live in a temporary work/
directory. A shorter smoke run is not evidence of the one-hour requirement.
"""

import argparse
import hashlib
import inspect
import json
import os
import platform
import signal
import statistics
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

# Must be set before importing Qt; normal application/user settings are untouched.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import psutil  # noqa: E402
from PySide6.QtCore import Qt, QTimer, qVersion  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from soak_support import AwakeGuard, HeartbeatFile, SchedulingMonitor  # noqa: E402

from embedded_toolkit.app import MainWindow  # noqa: E402
from embedded_toolkit.core.files import atomic_output  # noqa: E402
from embedded_toolkit.core.protocol import ProtocolConfig, StreamParser  # noqa: E402
from embedded_toolkit.services.serial_service import SerialService  # noqa: E402
from embedded_toolkit.services.settings import SettingsStore  # noqa: E402
from embedded_toolkit.ui.theme import apply_theme  # noqa: E402


def make_frame(sequence: int) -> bytes:
    """32 bytes: AA55, payload length 28, uint32 sequence, 24 bytes, SUM8."""
    payload = sequence.to_bytes(4, "little") + bytes(
        (sequence + index) & 255 for index in range(24)
    )
    prefix = b"\xaa\x55\x1c" + payload
    return prefix + bytes([sum(prefix) & 255])


def hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while block := stream.read(65536):
            digest.update(block)
            size += len(block)
    return size, digest.hexdigest()


def run_soak(
    seconds: float,
    baudrate: int,
    display_limit: int = 1000,
    heartbeat_path: str | Path | None = None,
    power_guard: dict | None = None,
) -> dict:
    if not 0 < seconds <= 86400:
        raise ValueError("Duration must be greater than zero and at most 86400 seconds")
    if baudrate <= 0 or not 100 <= display_limit <= 1000000:
        raise ValueError("Baud rate must be positive; display limit must be 100–1000000")
    if QApplication.instance() is not None:
        raise RuntimeError("Run this GUI soak in its own process, without an existing QApplication")
    rate = baudrate / 10
    planned_frames = int(seconds * rate // 32)
    if planned_frames < 1 or planned_frames >= 2**32:
        raise ValueError("Duration/rate must produce 1–4294967295 complete 32-byte frames")
    planned_bytes = planned_frames * 32
    frames_per_block = max(1, min(125, int(rate * 0.02) // 32))
    stop = threading.Event()
    writer_done = threading.Event()
    callback_lock = threading.Lock()
    tx_digest, callback_digest = hashlib.sha256(), hashlib.sha256()
    forwarded_digest, parsed_digest = hashlib.sha256(), hashlib.sha256()
    callback_bytes = 0
    forwarded_bytes = 0
    queued_bytes = 0
    parsed_frames = 0
    sequence_gaps = 0
    malformed_frames = 0
    errors: list[str] = []
    writer_started = 0.0
    pacing_elapsed = 0.0
    pacing_completed = False
    writer_finished = 0.0
    heartbeat_delays: list[float] = []
    heartbeat_interval = 0.1
    process = psutil.Process()
    baseline_rss = process.memory_info().rss
    peak_rss = baseline_rss
    started_utc = datetime.now(UTC).isoformat()
    total_start = time.perf_counter()
    scheduling = SchedulingMonitor()
    live = HeartbeatFile(heartbeat_path, "serial-gui", started_utc)
    live.base["power_guard"] = dict(power_guard or {})
    live.write({"running": True, "state": "starting", "requested_seconds": seconds})
    parser = StreamParser(ProtocolConfig())
    application = QApplication(["embedded-toolkit-gui-soak"])
    application.setApplicationName("Embedded Toolkit GUI Soak")
    application.setOrganizationName("EmbeddedToolkitSoak")
    application.setStyle("Fusion")
    application.setQuitOnLastWindowClosed(False)
    work = Path("work")
    work.mkdir(exist_ok=True)
    source_hashes = {}
    package = Path(__file__).resolve().parents[1] / "src/embedded_toolkit"
    for name in (
        "app.py",
        "ui/communication_pages.py",
        "core/protocol.py",
        "services/serial_service.py",
    ):
        source_hashes[name] = hashlib.sha256((package / name).read_bytes()).hexdigest()

    with tempfile.TemporaryDirectory(prefix="serial-gui-soak-", dir=work) as directory:
        root = Path(directory)
        settings = SettingsStore(root / "settings.json")
        settings.data["theme"] = "dark"
        settings.data["serial"]["max_lines"] = display_limit
        apply_theme(application, "dark")
        window = MainWindow(settings)
        window.resize(1366, 768)
        serial_page = window.pages["SerialPage"]
        protocol_page = window.pages["ProtocolPage"]
        class_hashes = {
            kind.__name__: hashlib.sha256(inspect.getsource(kind).encode("utf-8")).hexdigest()
            for kind in (SerialService, type(serial_page), type(protocol_page))
        }
        serial_page.receive_mode.setCurrentText("HEX")
        serial_page.port.setCurrentText("loop://")
        serial_page.baud.setCurrentText(str(baudrate))
        serial_page.set_max_lines(display_limit)
        protocol_page.config_text.setPlainText(ProtocolConfig().to_json())
        protocol_page.apply_config()
        protocol_page.live.setChecked(True)
        raw_path = root / "raw-rx.bin"

        def verify_forwarded(data: bytes) -> None:
            nonlocal forwarded_bytes, parsed_frames, sequence_gaps, malformed_frames
            forwarded_bytes += len(data)
            forwarded_digest.update(data)
            for frame in parser.feed(data):
                sequence = int.from_bytes(frame.raw[3:7], "little")
                if sequence != parsed_frames or frame.stream_offset != parsed_frames * 32:
                    sequence_gaps += 1
                if frame.raw != make_frame(sequence):
                    malformed_frames += 1
                parsed_digest.update(frame.raw)
                parsed_frames += 1

        serial_page.received.connect(verify_forwarded)
        serial_page.toggle_connection()
        service = serial_page.service
        if service is None:
            raise RuntimeError("Serial workspace failed to create a service")

        def receive(data: bytes) -> None:
            nonlocal callback_bytes
            with callback_lock:
                callback_bytes += len(data)
                callback_digest.update(data)
            serial_page._queue_received(data)

        # No bytes are sent until this observer and the raw recording are attached.
        service.on_receive = receive
        service.start_recording(raw_path)

        def write_frames() -> None:
            nonlocal queued_bytes, writer_started, pacing_elapsed, writer_finished, pacing_completed
            sequence = 0
            try:
                deadline = time.perf_counter() + 5
                while not service.connected and not stop.is_set():
                    if not service.running or time.perf_counter() > deadline:
                        raise RuntimeError(service.last_error or "Loopback connection timed out")
                    stop.wait(0.005)
                writer_started = time.perf_counter()
                scheduling.tick("writer", frames_per_block * 32 / rate)
                while sequence < planned_frames and not stop.is_set():
                    frame_deadline = writer_started + queued_bytes / rate
                    delay = frame_deadline - time.perf_counter()
                    if delay > 0 and stop.wait(delay):
                        break
                    scheduling.tick("writer", frames_per_block * 32 / rate)
                    scheduling.check_deadline(frame_deadline)
                    count = min(frames_per_block, planned_frames - sequence)
                    data = b"".join(make_frame(sequence + index) for index in range(count))
                    service.send(data)
                    tx_digest.update(data)
                    queued_bytes += len(data)
                    sequence += count
                delay = writer_started + seconds - time.perf_counter()
                if delay > 0:
                    stop.wait(delay)
                scheduling.tick("writer", frames_per_block * 32 / rate)
                scheduling.ensure_healthy()
                pacing_elapsed = time.perf_counter() - writer_started
                pacing_completed = sequence == planned_frames and not stop.is_set()
            except Exception as exc:
                errors.append(f"Writer: {type(exc).__name__}: {exc}")
            finally:
                if writer_started:
                    pacing_elapsed = time.perf_counter() - writer_started
                writer_finished = time.perf_counter()
                writer_done.set()

        writer = threading.Thread(target=write_frames, name="gui-soak-writer", daemon=False)
        writer.start()
        last_heartbeat = time.perf_counter()
        last_report = last_heartbeat
        next_live = last_heartbeat
        scheduling.tick("qt_heartbeat", heartbeat_interval)

        def heartbeat() -> None:
            nonlocal peak_rss, last_heartbeat, last_report, next_live
            now = time.perf_counter()
            heartbeat_delays.append(max(0, now - last_heartbeat - heartbeat_interval))
            last_heartbeat = now
            peak_rss = max(peak_rss, process.memory_info().rss)
            scheduling.tick("qt_heartbeat", heartbeat_interval)
            if now >= next_live:
                live.write(
                    {
                        "running": True,
                        "state": "pacing" if not writer_done.is_set() else "draining",
                        "elapsed_seconds": now - total_start,
                        "requested_seconds": seconds,
                        "queued_bytes": queued_bytes,
                        "tx_bytes": service.tx_bytes,
                        "rx_bytes": service.rx_bytes,
                        "parsed_frames": parsed_frames,
                        "forwarded_gui_bytes": forwarded_bytes,
                        "peak_rss_bytes": peak_rss,
                        "last_error": service.last_error,
                        "live_backlog_dropped_bytes": serial_page._live_dropped,
                        "scheduling": scheduling.report(),
                    }
                )
                next_live = now + 5
            try:
                scheduling.ensure_healthy()
            except RuntimeError as exc:
                errors.append(str(exc))
                stop.set()
                application.quit()
                return
            if now - last_report >= 30:
                print(
                    f"GUI soak {now - total_start:.1f}s: TX={service.tx_bytes} "
                    f"RX={service.rx_bytes} protocol={parsed_frames} RSS={peak_rss}",
                    flush=True,
                )
                last_report = now
            if service.last_error:
                errors.append(service.last_error)
                stop.set()
                application.quit()
            elif serial_page._live_dropped:
                errors.append(f"Live protocol backlog dropped {serial_page._live_dropped} bytes")
                stop.set()
                application.quit()
            elif writer_done.is_set():
                complete = (
                    callback_bytes == queued_bytes
                    and forwarded_bytes == queued_bytes
                    and parsed_frames == planned_frames
                    and protocol_page.live_frames == planned_frames
                )
                if complete or now - writer_finished > 10 or errors:
                    if not complete:
                        errors.append(
                            "GUI/protocol did not drain all expected frames within 10 seconds"
                        )
                    application.quit()

        timer = QTimer()
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(int(heartbeat_interval * 1000))
        timer.timeout.connect(heartbeat)
        timer.start()
        window.show()
        old_interrupt = signal.getsignal(signal.SIGINT)

        def interrupt(signum, frame):
            errors.append("Interrupted before completion")
            stop.set()
            application.quit()

        signal.signal(signal.SIGINT, interrupt)
        try:
            application.exec()
        finally:
            signal.signal(signal.SIGINT, old_interrupt)
            timer.stop()
            stop.set()
            writer.join(5)
            if writer.is_alive():
                errors.append("Writer thread did not stop within 5 seconds")
            try:
                serial_page.shutdown()
            except Exception as exc:
                errors.append(f"Shutdown: {type(exc).__name__}: {exc}")
            window.close()
        raw_size, raw_digest = hash_file(raw_path)
        expected_digest = tx_digest.hexdigest()
        callback_verified = (
            callback_bytes == queued_bytes and callback_digest.hexdigest() == expected_digest
        )
        raw_verified = raw_size == queued_bytes and raw_digest == expected_digest
        forwarded_verified = (
            forwarded_bytes == queued_bytes and forwarded_digest.hexdigest() == expected_digest
        )
        protocol_verified = (
            parsed_frames == planned_frames
            and protocol_page.live_frames == planned_frames
            and parsed_digest.hexdigest() == expected_digest
            and not sequence_gaps
            and not malformed_frames
            and not parser.discarded
            and not parser.invalid_frames
            and not parser.buffer
            and not protocol_page.parser.discarded
            and not protocol_page.parser.invalid_frames
            and not protocol_page.parser.buffer
        )
        if queued_bytes != planned_bytes or service.tx_bytes != planned_bytes:
            errors.append("Planned, queued and actual TX byte counts do not match")
        if service.rx_bytes != callback_bytes:
            errors.append("Service RX byte count differs from callback byte count")
        if not all((callback_verified, raw_verified, forwarded_verified, protocol_verified)):
            errors.append("One or more byte/frame counts or SHA-256 validations failed")
        delays = sorted(heartbeat_delays)

        def percentile(fraction: float) -> float:
            return delays[min(len(delays) - 1, int(len(delays) * fraction))] if delays else 0

        result = {
            "passed": not errors and pacing_completed and not scheduling.report()["gap_count"],
            "pid": os.getpid(),
            "finished_utc": datetime.now(UTC).isoformat(),
            "backend": "loop://",
            "hardware": False,
            "gui": "actual MainWindow / SerialPage / ProtocolPage",
            "qt_platform": application.platformName(),
            "qt_version": qVersion(),
            "requested_seconds": seconds,
            "pacing_elapsed_seconds": pacing_elapsed,
            "total_elapsed_seconds": time.perf_counter() - total_start,
            "is_full_60_minute_run": seconds >= 3600
            and pacing_completed
            and pacing_elapsed >= 3600
            and not scheduling.report()["gap_count"],
            "pacing_completed": pacing_completed,
            "scheduling": scheduling.report(),
            "started_utc": started_utc,
            "platform": platform.platform(),
            "python": sys.version,
            "source_sha256": source_hashes,
            "source_class_sha256": class_hashes,
            "baudrate": baudrate,
            "framing": "8N1 (10 wire bits per byte)",
            "target_bytes_per_second": rate,
            "pattern": "32-byte AA55 + length28 + uint32 sequence + 24 generated bytes + SUM8",
            "frames_per_transmit_block": frames_per_block,
            "planned_bytes": planned_bytes,
            "planned_frames": planned_frames,
            "queued_bytes": queued_bytes,
            "actual_tx_bytes": service.tx_bytes,
            "actual_rx_bytes": service.rx_bytes,
            "callback_bytes": callback_bytes,
            "raw_recording_bytes": raw_size,
            "forwarded_gui_bytes": forwarded_bytes,
            "parsed_frames": parsed_frames,
            "protocol_workspace_frames": protocol_page.live_frames,
            "sequence_gaps": sequence_gaps,
            "malformed_frames": malformed_frames,
            "parser_discarded_bytes": parser.discarded,
            "parser_invalid_frames": parser.invalid_frames,
            "parser_pending_bytes": len(parser.buffer),
            "workspace_discarded_bytes": protocol_page.parser.discarded,
            "workspace_invalid_frames": protocol_page.parser.invalid_frames,
            "live_backlog_dropped_bytes": serial_page._live_dropped,
            "expected_sha256": expected_digest,
            "callback_sha256": callback_digest.hexdigest(),
            "raw_recording_sha256": raw_digest,
            "forwarded_gui_sha256": forwarded_digest.hexdigest(),
            "parsed_frames_sha256": parsed_digest.hexdigest(),
            "callback_verified": callback_verified,
            "raw_recording_verified": raw_verified,
            "gui_forwarding_verified": forwarded_verified,
            "protocol_verified": protocol_verified,
            "display_limit_lines": display_limit,
            "serial_display_blocks": serial_page.receive_text.document().blockCount(),
            "protocol_display_blocks": protocol_page.result.document().blockCount(),
            "display_evictions": service.evicted_records,
            "baseline_rss_bytes": baseline_rss,
            "peak_rss_bytes": peak_rss,
            "rss_increase_bytes": max(0, peak_rss - baseline_rss),
            "heartbeat_interval_seconds": heartbeat_interval,
            "heartbeat_samples": len(delays),
            "heartbeat_max_lag_seconds": max(delays, default=0),
            "heartbeat_mean_lag_seconds": statistics.mean(delays) if delays else 0,
            "heartbeat_p95_lag_seconds": percentile(0.95),
            "heartbeat_p99_lag_seconds": percentile(0.99),
            "errors": errors,
            "limitations": [
                "Software loopback and offscreen Qt only; physical UART/USB drivers "
                "are not tested.",
                "A run shorter than 3600 seconds is not the one-hour acceptance run.",
                "RSS and event-loop lag are sampled, not exact allocation or scheduling maxima.",
                "Generated RX data/settings are temporary and removed after hash verification.",
            ],
        }
    return result


def main() -> int:
    arguments = argparse.ArgumentParser(description=__doc__)
    arguments.add_argument("--seconds", type=float, default=3600)
    arguments.add_argument("--baudrate", type=int, default=115200)
    arguments.add_argument("--display-limit", type=int, default=1000)
    arguments.add_argument("--output", type=Path, default=Path("docs/SERIAL_GUI_SOAK.json"))
    arguments.add_argument("--heartbeat", type=Path, default=Path("work/SERIAL_GUI_LIVE.json"))
    args = arguments.parse_args()
    try:
        with AwakeGuard() as guard:
            report = run_soak(
                args.seconds, args.baudrate, args.display_limit, args.heartbeat, guard.status
            )
        report["power_guard"] = guard.status
    except ValueError as exc:
        arguments.error(str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with atomic_output(args.output, overwrite=True) as stream:
        stream.write(json.dumps(report, indent=2).encode("utf-8"))
    HeartbeatFile(args.heartbeat, "serial-gui", report["started_utc"]).write(
        {
            "running": False,
            "state": "completed",
            "passed": report["passed"],
            "finished_utc": report["finished_utc"],
            "requested_seconds": report["requested_seconds"],
            "pacing_elapsed_seconds": report["pacing_elapsed_seconds"],
            "is_full_60_minute_run": report["is_full_60_minute_run"],
            "report": str(args.output),
            "tx_bytes": report["actual_tx_bytes"],
            "rx_bytes": report["actual_rx_bytes"],
            "parsed_frames": report["parsed_frames"],
            "scheduling": report["scheduling"],
            "power_guard": report["power_guard"],
            "errors": report["errors"],
        }
    )
    print(json.dumps(report, indent=2), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
