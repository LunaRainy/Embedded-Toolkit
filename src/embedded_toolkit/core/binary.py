"""Paged binary editing and chunked comparison without whole-file GUI expansion."""

import csv
import io
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event

from embedded_toolkit.core.files import atomic_output, check_range
from embedded_toolkit.core.firmware import CHUNK, Progress, checkpoint

MAX_EDIT = 16 * CHUNK


class BinaryEditor:
    """Copy-on-save editor. Only changed bytes and bounded undo records live in RAM."""

    def __init__(self, path: str | Path, base: int = 0):
        self.path = Path(path)
        self.size = self.path.stat().st_size
        self.source_version = self.path.stat().st_mtime_ns
        if base < 0 or base + self.size > 1 << 64:
            raise ValueError("Invalid 64-bit load address")
        self.base = base
        self.changes: dict[int, int] = {}
        self.history: list[tuple[int, bytes, bytes]] = []
        self.future: list[tuple[int, bytes, bytes]] = []
        self.undo_evicted = 0

    def read(self, offset: int, length: int) -> bytes:
        check_range(self.size, offset, length)
        if length > MAX_EDIT:
            raise ValueError("Read a page of at most 16 MiB")
        source_stat = self.path.stat()
        if source_stat.st_mtime_ns != self.source_version or source_stat.st_size != self.size:
            raise ValueError("Source file changed/truncated; reopen it")
        with self.path.open("rb") as stream:
            stream.seek(offset)
            data = bytearray(stream.read(length))
        if len(data) != length:
            raise ValueError("Source file was truncated; reopen it")
        if self.changes:
            if len(self.changes) < length:
                for position, byte in self.changes.items():
                    if offset <= position < offset + length:
                        data[position - offset] = byte
            else:
                for index in range(length):
                    if offset + index in self.changes:
                        data[index] = self.changes[offset + index]
        return bytes(data)

    def page(self, offset: int = 0, rows: int = 128, width: int = 16) -> str:
        if width not in (8, 16, 32) or not 1 <= rows <= 4096:
            raise ValueError("Width must be 8/16/32; rows must be 1..4096")
        check_range(self.size, offset, 0)
        data = self.read(offset, min(rows * width, self.size - offset))
        lines = [
            "Offset            Address           Hexadecimal bytes"
            + " " * max(1, width * 3 - 16)
            + "ASCII"
        ]
        for position in range(0, len(data), width):
            block = data[position : position + width]
            ascii_text = "".join(chr(byte) if 32 <= byte < 127 else "." for byte in block)
            lines.append(
                f"{offset + position:016X}  {self.base + offset + position:016X}  "
                f"{block.hex(' ').upper():<{width * 3}} {ascii_text}"
            )
        return "\n".join(lines)

    def edit(self, offset: int, data: bytes) -> None:
        check_range(self.size, offset, len(data))
        if len(data) > MAX_EDIT or len(self.changes) + len(data) > MAX_EDIT:
            raise ValueError("Edited-byte budget exceeds 16 MiB; save and reopen")
        original = self.read(offset, len(data))
        self._apply(offset, data)
        self.history.append((offset, original, data))
        self.future.clear()
        while (
            len(self.history) > 1000
            or sum(len(before) + len(after) for _, before, after in self.history) > MAX_EDIT * 2
        ):
            self.history.pop(0)
            self.undo_evicted += 1

    def _apply(self, offset: int, data: bytes) -> None:
        for index, byte in enumerate(data):
            self.changes[offset + index] = byte

    def fill(self, offset: int, length: int, value: int) -> None:
        check_range(self.size, offset, length)
        if not 0 <= value <= 255:
            raise ValueError("Fill byte must be 0..255")
        if length > MAX_EDIT:
            raise ValueError("One fill operation is limited to 16 MiB")
        self.edit(offset, bytes([value]) * length)

    def undo(self) -> bool:
        if not self.history:
            return False
        offset, before, after = self.history.pop()
        self._apply(offset, before)
        self.future.append((offset, before, after))
        return True

    def redo(self) -> bool:
        if not self.future:
            return False
        offset, before, after = self.future.pop()
        self._apply(offset, after)
        self.history.append((offset, before, after))
        return True

    def search(
        self,
        pattern: bytes,
        start: int = 0,
        *,
        progress: Progress = None,
        cancel: Event | None = None,
        max_results: int = 10000,
    ) -> list[int]:
        if not pattern or len(pattern) > CHUNK:
            raise ValueError("Search pattern must contain 1..1048576 bytes")
        check_range(self.size, start, 0)
        if max_results < 1:
            raise ValueError("Maximum result count must be positive")
        matches, position = [], start
        overlap = b""
        while position < self.size:
            checkpoint(cancel)
            block = self.read(position, min(CHUNK, self.size - position))
            data = overlap + block
            found = data.find(pattern)
            while found >= 0:
                matches.append(position - len(overlap) + found)
                if len(matches) >= max_results:
                    return matches
                found = data.find(pattern, found + 1)
            overlap = data[-(len(pattern) - 1) :] if len(pattern) > 1 else b""
            position += len(block)
            if progress:
                progress(int(position * 100 / max(self.size, 1)))
        checkpoint(cancel)
        return matches

    def export_range(
        self,
        destination: str | Path,
        offset: int,
        length: int,
        *,
        overwrite: bool = False,
        progress: Progress = None,
        cancel: Event | None = None,
    ) -> None:
        check_range(self.size, offset, length)
        if self.path.resolve() == Path(destination).resolve():
            raise ValueError("Source overwrite is disabled; choose another destination")
        with atomic_output(destination, overwrite=overwrite) as output:
            done = 0
            while done < length:
                checkpoint(cancel)
                block = self.read(offset + done, min(CHUNK, length - done))
                output.write(block)
                done += len(block)
                if progress:
                    progress(int(done * 100 / max(length, 1)))
            checkpoint(cancel)

    def save_as(
        self,
        destination: str | Path,
        *,
        overwrite: bool = False,
        progress: Progress = None,
        cancel: Event | None = None,
    ) -> None:
        self.export_range(
            destination, 0, self.size, overwrite=overwrite, progress=progress, cancel=cancel
        )

    def save_in_place(
        self,
        *,
        confirmed: bool = False,
        backup: bool = True,
        progress: Progress = None,
        cancel: Event | None = None,
    ) -> str | None:
        """Explicitly authorized replacement with a unique, unmodified source backup.

        Output bytes are read back before replacement. Cancellation or failure leaves
        the source untouched. A successfully created backup remains available on failure.
        """
        if not confirmed:
            raise PermissionError("Overwriting the source requires explicit confirmation")
        checkpoint(cancel)
        self.read(0, 0)  # Reject an externally changed source even for empty files.
        backup_path = None
        if backup:
            backup_path = self.path.with_name(self.path.name + ".bak")
            index = 1
            while backup_path.exists():
                backup_path = self.path.with_name(f"{self.path.name}.bak.{index}")
                index += 1
                if index > 10000:
                    raise ValueError("Too many backup files; choose a different source location")
            with self.path.open("rb") as source, atomic_output(backup_path) as output:
                done = 0
                while block := source.read(CHUNK):
                    checkpoint(cancel)
                    output.write(block)
                    done += len(block)
                    if progress:
                        progress(int(done * 20 / max(self.size, 1)))
                self.read(0, 0)
                checkpoint(cancel)
        with atomic_output(self.path, overwrite=True) as output:
            done = 0
            while done < self.size:
                checkpoint(cancel)
                block = self.read(done, min(CHUNK, self.size - done))
                output.write(block)
                done += len(block)
                if progress:
                    progress(20 + int(done * 40 / max(self.size, 1)))
            output.flush()
            output.seek(0)
            done = 0
            while done < self.size:
                checkpoint(cancel)
                length = min(CHUNK, self.size - done)
                if output.read(length) != self.read(done, length):
                    raise ValueError(f"Edited output readback failed at offset {done:#x}")
                done += length
                if progress:
                    progress(60 + int(done * 40 / max(self.size, 1)))
            checkpoint(cancel)
        self.source_version = self.path.stat().st_mtime_ns
        self.changes.clear()
        self.history.clear()
        self.future.clear()
        return str(backup_path) if backup_path is not None else None


@dataclass
class Difference:
    start: int
    end: int
    kind: str


@dataclass
class CompareReport:
    left_size: int
    right_size: int
    mode: str
    same: int = 0
    different: int = 0
    left_only: int = 0
    right_only: int = 0
    ignored: int = 0
    first_difference: int | None = None
    last_difference: int | None = None
    intervals: list[Difference] = field(default_factory=list)
    intervals_truncated: bool = False

    @property
    def difference_ratio(self) -> float:
        total = self.same + self.different + self.left_only + self.right_only
        return (self.different + self.left_only + self.right_only) / total if total else 0.0

    def to_dict(self) -> dict:
        return asdict(self) | {
            "difference_ratio": self.difference_ratio,
            "size_difference": self.right_size - self.left_size,
            "interval_convention": "half-open [start,end)",
        }

    def export(self, path: str | Path, *, overwrite: bool = False) -> None:
        suffix = Path(path).suffix.lower()
        if suffix == ".json":
            text = json.dumps(self.to_dict(), indent=2)
        elif suffix == ".csv":
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer)
            writer.writerow(["start", "end_exclusive", "kind"])
            for interval in self.intervals:
                writer.writerow([interval.start, interval.end, interval.kind])
            writer.writerow(["intervals_truncated", self.intervals_truncated, ""])
            text = buffer.getvalue()
        else:
            text = json.dumps(self.to_dict(), indent=2)
        with atomic_output(path, overwrite=overwrite) as output:
            output.write(text.encode("utf-8"))


def compare_files(
    left: str | Path,
    right: str | Path,
    *,
    mode: str = "offset",
    left_base: int = 0,
    right_base: int = 0,
    ignore_ranges: list[tuple[int, int]] | None = None,
    progress: Progress = None,
    cancel: Event | None = None,
    max_intervals: int = 100000,
) -> CompareReport:
    """Compare the union of file ranges. Missing bytes remain a distinct category.

    Ignore ranges are half-open in the selected coordinate system (offset or address).
    Disjoint address gaps occupied by neither file do not count toward the ratio.
    """
    left, right = Path(left), Path(right)
    sizes = left.stat().st_size, right.stat().st_size
    if mode not in ("offset", "address"):
        raise ValueError("Comparison mode must be offset or address")
    bases = (0, 0) if mode == "offset" else (left_base, right_base)
    if any(base < 0 or base + size > 1 << 64 for base, size in zip(bases, sizes, strict=True)):
        raise ValueError("Invalid 64-bit file address range")
    ignored = sorted(ignore_ranges or [])
    for start, end in ignored:
        if start < 0 or end <= start:
            raise ValueError("Ignore ranges must be nonempty half-open ranges")
    if max_intervals < 1:
        raise ValueError("Maximum interval count must be positive")
    report = CompareReport(*sizes, mode)
    points = sorted(
        {
            bases[0],
            bases[0] + sizes[0],
            bases[1],
            bases[1] + sizes[1],
            *(point for pair in ignored for point in pair),
        }
    )
    total = sum(sizes)
    done = 0

    def record(start: int, end: int, kind: str) -> None:
        count = end - start
        setattr(report, kind, getattr(report, kind) + count)
        if kind in ("same", "ignored"):
            return
        report.first_difference = (
            start if report.first_difference is None else report.first_difference
        )
        report.last_difference = end - 1
        if (
            report.intervals
            and report.intervals[-1].end == start
            and report.intervals[-1].kind == kind
        ):
            report.intervals[-1].end = end
        elif len(report.intervals) < max_intervals:
            report.intervals.append(Difference(start, end, kind))
        else:
            report.intervals_truncated = True

    with left.open("rb") as left_stream, right.open("rb") as right_stream:
        for start, end in zip(points, points[1:], strict=False):
            has_left = bases[0] <= start < bases[0] + sizes[0]
            has_right = bases[1] <= start < bases[1] + sizes[1]
            if not has_left and not has_right:
                continue
            checkpoint(cancel)
            if any(a <= start and end <= b for a, b in ignored):
                record(start, end, "ignored")
                continue
            if not has_left or not has_right:
                record(start, end, "left_only" if has_left else "right_only")
                continue
            left_stream.seek(start - bases[0])
            right_stream.seek(start - bases[1])
            position = start
            while position < end:
                checkpoint(cancel)
                amount = min(CHUNK, end - position)
                block_left, block_right = left_stream.read(amount), right_stream.read(amount)
                if len(block_left) != amount or len(block_right) != amount:
                    raise ValueError("A file changed/truncated during comparison")
                if block_left == block_right:
                    record(position, position + amount, "same")
                else:
                    run_start, previous = 0, block_left[0] == block_right[0]
                    for index in range(1, amount):
                        equal = block_left[index] == block_right[index]
                        if equal != previous:
                            record(
                                position + run_start,
                                position + index,
                                "same" if previous else "different",
                            )
                            run_start, previous = index, equal
                    record(
                        position + run_start, position + amount, "same" if previous else "different"
                    )
                position += amount
                done += amount * 2
                if progress:
                    progress(min(99, int(done * 100 / max(total, 1))))
        checkpoint(cancel)
    if progress:
        progress(100)
    return report
