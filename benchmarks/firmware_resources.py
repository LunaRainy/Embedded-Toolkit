"""Compare generated HEX parser Python-heap peaks; no hardware or network required.

Run with ``uv run python benchmarks/firmware_resources.py``. Tracing overhead is
included in timings; this is a memory experiment, not a throughput benchmark.
"""

import gc
import json
import platform
import tempfile
import time
import tracemalloc
from pathlib import Path

from intelhex import IntelHex

from embedded_toolkit.core.firmware import FirmwareImage, export_hex


def measure(loader):
    gc.collect()
    tracemalloc.start()
    started = time.perf_counter()
    result = loader()
    elapsed = time.perf_counter() - started
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return result, {
        "seconds": elapsed,
        "python_heap_peak_bytes": peak,
        "python_heap_retained_bytes": current,
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="firmware-resource-") as directory:
        directory = Path(directory)
        source = directory / "source.bin"
        source.write_bytes(bytes(range(256)) * 4096)
        hex_path = directory / "source.hex"
        export_hex(FirmwareImage.open(source, 0), hex_path)
        reference, reference_stats = measure(lambda: IntelHex(str(hex_path)))
        assert len(reference) == source.stat().st_size
        for address in (0, 65535, 65536, source.stat().st_size - 1):
            assert reference[address] == address % 256
        del reference
        actual, actual_stats = measure(lambda: FirmwareImage.open(hex_path))
        assert sum(segment.file_size for segment in actual.segments) == source.stat().st_size
        assert all(
            segment.data == bytes(range(256)) * (len(segment.data) // 256)
            for segment in actual.segments
        )
        print(
            json.dumps(
                {
                    "environment": {
                        "platform": platform.platform(),
                        "python": platform.python_version(),
                    },
                    "generated_data_bytes": source.stat().st_size,
                    "source_hex_bytes": hex_path.stat().st_size,
                    "record_data_bytes": 16,
                    "measurement": "tracemalloc Python heap; not process RSS",
                    "legacy_intelhex_dict": reference_stats,
                    "bounded_streaming_parser": actual_stats,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
