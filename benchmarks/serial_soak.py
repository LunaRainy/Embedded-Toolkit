"""Paced, deterministic serial loopback soak; no physical hardware is exercised.

python benchmarks/serial_soak.py --seconds 3600 --baudrate 115200
python benchmarks/serial_soak.py --seconds 60 --output docs/SERIAL_SOAK.json

Generated raw RX data lives only in an automatically removed work/ directory.
The display ring is intentionally small by default, so evictions happen during
short runs while independent RX and raw-file hashes still verify every byte.
"""

import argparse
import hashlib
import json
import os
import platform
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import psutil
from soak_support import AwakeGuard, HeartbeatFile, SchedulingMonitor

from embedded_toolkit.core.files import atomic_output
from embedded_toolkit.services.serial_service import SerialConfig, SerialService


def pattern_bytes(offset: int, length: int) -> bytes:
    """Deterministic sequence includes every byte value, across block boundaries."""
    return bytes((offset + index) & 0xFF for index in range(length))


def hash_file(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while block := stream.read(65536):
            digest.update(block)
            total += len(block)
    return total, digest.hexdigest()


def run_soak(
    seconds: float,
    baudrate: int,
    display_limit: int = 1000,
    heartbeat_path: str | Path | None = None,
    power_guard: dict | None = None,
) -> dict:
    """Pace 8N1 bytes at baud/10, checking actual callback and raw-file output."""
    if not 0 < seconds <= 86400:
        raise ValueError("Soak duration must be greater than zero and at most 86400 seconds")
    config = SerialConfig("loop://", baudrate=baudrate, display_limit=display_limit)
    config.validate()
    backend_source = Path(sys.modules[SerialService.__module__].__file__)
    backend_source_sha256 = hashlib.sha256(backend_source.read_bytes()).hexdigest()
    rate = baudrate / 10
    planned_bytes = int(seconds * rate)
    if planned_bytes < 1:
        raise ValueError("Duration and baud rate must produce at least one byte")
    block_size = max(1, min(4000, int(rate * 0.02)))
    tx_digest, rx_digest = hashlib.sha256(), hashlib.sha256()
    received = 0
    queued = 0
    received_lock = threading.Lock()
    errors: list[str] = []
    process = psutil.Process()
    baseline_rss = process.memory_info().rss
    peak_rss = baseline_rss
    sample_stop = threading.Event()
    sample_count = 0
    sample_interval = 0.01
    started_at = datetime.now(UTC).isoformat()
    started = time.perf_counter()
    pacing_start = 0.0
    pacing_completed = False
    scheduling = SchedulingMonitor()
    live = HeartbeatFile(heartbeat_path, "serial-service", started_at)
    live.base["power_guard"] = dict(power_guard or {})
    live.write({"running": True, "state": "starting", "requested_seconds": seconds})

    def sample() -> None:
        nonlocal peak_rss, sample_count
        next_live = 0.0
        try:
            while not sample_stop.wait(sample_interval):
                scheduling.tick("rss_sampler", sample_interval)
                peak_rss = max(peak_rss, process.memory_info().rss)
                sample_count += 1
                now = time.perf_counter()
                if now >= next_live:
                    live.write(
                        {
                            "running": True,
                            "state": "pacing",
                            "elapsed_seconds": now - started,
                            "requested_seconds": seconds,
                            "queued_bytes": queued,
                            "tx_bytes": service.tx_bytes,
                            "rx_bytes": received,
                            "peak_rss_bytes": peak_rss,
                            "last_error": service.last_error,
                            "scheduling": scheduling.report(),
                        }
                    )
                    next_live = now + 5
        except Exception as exc:
            errors.append(f"Sampler: {type(exc).__name__}: {exc}")

    def receive(data: bytes) -> None:
        nonlocal received
        with received_lock:
            received += len(data)
            rx_digest.update(data)

    work = Path("work")
    work.mkdir(exist_ok=True)
    sampler = threading.Thread(target=sample, name="soak-rss-sampler")
    pacing_elapsed = 0.0
    with tempfile.TemporaryDirectory(prefix="serial-soak-", dir=work) as directory:
        raw_path = Path(directory) / "raw-rx.bin"
        service = SerialService(config, receive)
        sampler.start()
        try:
            service.start_recording(raw_path)
            service.start()
            connect_deadline = time.perf_counter() + 5
            while not service.connected:
                if not service.running or time.perf_counter() > connect_deadline:
                    raise RuntimeError(service.last_error or "Loopback connection timed out")
                time.sleep(0.005)
            pacing_start = time.perf_counter()
            scheduling.tick("writer", block_size / rate)
            next_heartbeat = pacing_start + 30
            while queued < planned_bytes:
                if service.last_error or not service.connected:
                    raise RuntimeError(service.last_error or "Loopback disconnected")
                if errors:
                    raise RuntimeError(errors[0])
                deadline = pacing_start + queued / rate
                delay = deadline - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                scheduling.tick("writer", block_size / rate)
                scheduling.check_deadline(deadline)
                data = pattern_bytes(queued, min(block_size, planned_bytes - queued))
                service.send(data)
                tx_digest.update(data)
                queued += len(data)
                now = time.perf_counter()
                if now >= next_heartbeat:
                    print(
                        json.dumps(
                            {
                                "elapsed_seconds": now - pacing_start,
                                "queued_bytes": queued,
                                "received_bytes": received,
                                "rss_bytes": process.memory_info().rss,
                                "last_error": service.last_error,
                            }
                        ),
                        flush=True,
                    )
                    next_heartbeat = now + 30
            # Keep the observation window open for the entire requested interval.
            delay = pacing_start + seconds - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            scheduling.tick("writer", block_size / rate)
            scheduling.ensure_healthy()
            pacing_elapsed = time.perf_counter() - pacing_start
            pacing_completed = True
            deadline = time.perf_counter() + 5
            while received < queued and time.perf_counter() < deadline:
                if service.last_error or not service.running:
                    raise RuntimeError(service.last_error or "Loopback worker stopped")
                time.sleep(0.005)
            if received < queued:
                errors.append(f"Timed out waiting for RX: received {received} of {queued}")
        except (Exception, KeyboardInterrupt) as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            if pacing_start:
                pacing_elapsed = time.perf_counter() - pacing_start
            try:
                service.stop()
            except Exception as exc:
                errors.append(f"Shutdown: {type(exc).__name__}: {exc}")
            sample_stop.set()
            sampler.join()
            peak_rss = max(peak_rss, process.memory_info().rss)
        elapsed = time.perf_counter() - started
        if service.last_error and service.last_error not in errors:
            errors.append(service.last_error)
        if queued != planned_bytes:
            errors.append(f"Only {queued} of {planned_bytes} planned bytes were queued")
        if service.tx_bytes != queued:
            errors.append(f"TX accounting differs: {service.tx_bytes} != {queued}")
        if service.rx_bytes != received:
            errors.append(f"RX accounting differs: {service.rx_bytes} != {received}")
        raw_size, raw_sha256 = hash_file(raw_path) if raw_path.exists() else (0, "")
        tx_sha256, rx_sha256 = tx_digest.hexdigest(), rx_digest.hexdigest()
        callback_verified = received == queued and rx_sha256 == tx_sha256
        raw_verified = raw_size == queued and raw_sha256 == tx_sha256
        if not callback_verified:
            errors.append("RX callback length/SHA-256 does not match the queued input")
        if not raw_verified:
            errors.append("Raw recording length/SHA-256 does not match the queued input")
        return {
            "backend": "loop://",
            "pid": os.getpid(),
            "finished_utc": datetime.now(UTC).isoformat(),
            "backend_source_sha256": backend_source_sha256,
            "hardware": False,
            "passed": not errors
            and callback_verified
            and raw_verified
            and pacing_completed
            and not scheduling.report()["gap_count"],
            "requested_seconds": seconds,
            "pacing_elapsed_seconds": pacing_elapsed,
            "total_elapsed_seconds": elapsed,
            "is_full_60_minute_run": seconds >= 3600
            and pacing_completed
            and pacing_elapsed >= 3600
            and not scheduling.report()["gap_count"],
            "pacing_completed": pacing_completed,
            "scheduling": scheduling.report(),
            "started_utc": started_at,
            "platform": platform.platform(),
            "python": sys.version,
            "baudrate": baudrate,
            "framing": "8N1 (10 wire bits per byte)",
            "target_bytes_per_second": rate,
            "nominal_interval_seconds": block_size / rate,
            "block_size_bytes": block_size,
            "pattern": "byte[index] = index modulo 256; generated locally",
            "planned_bytes": planned_bytes,
            "queued_bytes": queued,
            "tx_bytes": service.tx_bytes,
            "received_bytes": received,
            "raw_recording_bytes": raw_size,
            "expected_sha256": tx_sha256,
            "received_sha256": rx_sha256,
            "raw_recording_sha256": raw_sha256,
            "callback_verified": callback_verified,
            "raw_recording_verified": raw_verified,
            "display_limit_records": display_limit,
            "display_evictions": service.evicted_records,
            "baseline_rss_bytes": baseline_rss,
            "peak_rss_bytes": peak_rss,
            "rss_increase_bytes": max(0, peak_rss - baseline_rss),
            "rss_sample_interval_seconds": sample_interval,
            "rss_samples": sample_count,
            "errors": errors,
            "limitations": [
                "Software loopback only; physical UART, USB drivers and disconnects "
                "are not tested.",
                "This script does not run the GUI event loop or protocol workspace.",
                "A run shorter than 3600 seconds does not satisfy the 60-minute soak requirement.",
                "Peak RSS is sampled, not an exact allocation peak.",
                "Generated raw data is temporary and is removed after verification.",
            ],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=3600)
    parser.add_argument("--baudrate", type=int, default=115200)
    parser.add_argument("--display-limit", type=int, default=1000)
    parser.add_argument("--output", type=Path, default=Path("docs/SERIAL_SOAK.json"))
    parser.add_argument("--heartbeat", type=Path, default=Path("work/SERIAL_SERVICE_LIVE.json"))
    args = parser.parse_args()
    try:
        with AwakeGuard() as guard:
            result = run_soak(
                args.seconds, args.baudrate, args.display_limit, args.heartbeat, guard.status
            )
        result["power_guard"] = guard.status
    except ValueError as exc:
        parser.error(str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with atomic_output(args.output, overwrite=True) as output:
        output.write(json.dumps(result, indent=2).encode("utf-8"))
    HeartbeatFile(args.heartbeat, "serial-service", result["started_utc"]).write(
        {
            "running": False,
            "state": "completed",
            "passed": result["passed"],
            "finished_utc": result["finished_utc"],
            "requested_seconds": result["requested_seconds"],
            "pacing_elapsed_seconds": result["pacing_elapsed_seconds"],
            "is_full_60_minute_run": result["is_full_60_minute_run"],
            "report": str(args.output),
            "tx_bytes": result["tx_bytes"],
            "rx_bytes": result["received_bytes"],
            "scheduling": result["scheduling"],
            "power_guard": result["power_guard"],
            "errors": result["errors"],
        }
    )
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
