"""Repeatable real file-size benchmark. Generated inputs stay outside Git.

python benchmarks/large_files.py --size-mib 1024 --output docs/BENCHMARK.json
Peak RSS includes interpreter/library memory; the delta is relative to each task.
"""

import argparse
import json
import platform
import sys
import tempfile
import threading
import time
from pathlib import Path

import psutil

from embedded_toolkit.core.binary import BinaryEditor, compare_files
from embedded_toolkit.core.logs import LogQuery, read_page, scan_logs


def measure(name, function):
    process = psutil.Process()
    baseline = process.memory_info().rss
    peak = baseline
    stop = threading.Event()

    def sample():
        nonlocal peak
        while not stop.wait(0.01):
            peak = max(peak, process.memory_info().rss)

    sampler = threading.Thread(target=sample)
    sampler.start()
    started = time.perf_counter()
    try:
        result = function()
    finally:
        elapsed = time.perf_counter() - started
        peak = max(peak, process.memory_info().rss)
        stop.set()
        sampler.join()
    return {
        "operation": name,
        "elapsed_seconds": elapsed,
        "baseline_rss_bytes": baseline,
        "peak_rss_bytes": peak,
        "rss_increase_bytes": max(0, peak - baseline),
        "result": result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size-mib", type=int, default=1024)
    parser.add_argument("--output", type=Path, default=Path("docs/BENCHMARK.json"))
    args = parser.parse_args()
    if args.size_mib < 1:
        parser.error("size-mib must be positive")
    size = args.size_mib * 1024 * 1024
    work = Path("work")
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="benchmark-", dir=work) as directory:
        directory = Path(directory)
        left, right = directory / "left.bin", directory / "right.bin"
        for path in (left, right):
            with path.open("wb") as stream:
                stream.truncate(size)
        with right.open("r+b") as stream:
            stream.seek(size - 1)
            stream.write(b"\xff")
        editor = BinaryEditor(left, base=0x08000000)
        records = [
            measure("binary_page_at_1GiB_boundary", lambda: len(editor.page(size - 4096))),
            measure("binary_full_compare", lambda: compare_files(left, right).to_dict()),
        ]
        log = directory / "generated.log"
        prefix = b"2026-11-29 12:00:00.123 INFO generated public benchmark record "
        line = prefix + b"x" * (1023 - len(prefix)) + b"\n"
        block = line * 1024
        with log.open("wb") as stream:
            for _ in range(args.size_mib):
                stream.write(block)
        records.append(measure("log_first_page", lambda: len(read_page(log)[0])))

        def scan():
            report = scan_logs(log, LogQuery(keywords=("generated",)), preview_limit=100)
            return {
                "total": report.total,
                "matched": report.matched,
                "preview": len(report.preview),
            }

        records.append(measure("log_full_search", scan))
    report = {
        "platform": platform.platform(),
        "python": sys.version,
        "cpu": platform.processor(),
        "logical_cpus": psutil.cpu_count(),
        "ram_bytes": psutil.virtual_memory().total,
        "file_size_bytes": size,
        "rss_sample_interval_seconds": 0.01,
        "notes": "Synthetic zero-filled binaries; one final byte differs. UTF-8 logs use "
        "1024-byte lines. OS cache is not purged; timings are warm-cache measurements.",
        "measurements": records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
