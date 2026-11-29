"""Bounded log following with partial records and explicit file generations.

Rename/replacement keeps the old descriptor long enough to drain bytes already
written to it, then follows the new path from offset zero. Writers must stop using
the old file before its observed EOF; no polling reader can recover an unobserved
file that was created and deleted entirely between polls. Copy-truncate/regrow is
detected by file size and bounded prefix/cursor anchors, not a whole-file rescan.
"""

import codecs
import os
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import BinaryIO

from embedded_toolkit.core.files import CancelledError
from embedded_toolkit.core.logs import (
    LogQuery,
    LogRecord,
    detect_encoding_sample,
    parse_level,
    parse_timestamp,
)


def _open_shared(path: Path) -> BinaryIO:
    """Permit Windows writers to rename/replace a file while its reader is open."""
    if os.name != "nt":
        return path.open("rb", buffering=0)
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except Exception:
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle(handle)
        raise
    return os.fdopen(descriptor, "rb", buffering=0)


def file_identity(stat: os.stat_result) -> tuple[int, int, int]:
    """Device and file ID survive rename and distinguish same-size replacement."""
    return (
        stat.st_dev,
        stat.st_ino,
        getattr(stat, "st_birthtime_ns", stat.st_ctime_ns) if not stat.st_ino else 0,
    )


@dataclass(frozen=True)
class FollowBatch:
    records: list[LogRecord]
    events: list[str]
    offset: int
    pending_bytes: int


class LogFollower:
    """Stateful, serialized follower. Call poll in a worker and close on shutdown.

    Incomplete EOF records remain pending until a delimiter arrives. Rotation or
    truncation finalizes an old unterminated record once, marked complete=False.
    Returned text previews are bounded, while offsets include every original byte.
    Cancellation retains completed records for the next poll rather than losing them.
    """

    def __init__(
        self,
        path: str | Path,
        encoding: str = "utf-8",
        max_line_bytes: int = 256 * 1024,
        query: LogQuery | None = None,
        offset: int = 0,
    ):
        if not 1 <= max_line_bytes <= 16 * 1024 * 1024:
            raise ValueError("Log preview limit must be between 1 byte and 16 MiB")
        if offset < 0:
            raise ValueError("Initial log offset cannot be negative")
        if encoding != "auto":
            codecs.lookup(encoding)
        if query:
            query.validate()
        self.path = Path(path)
        self.requested_encoding = encoding
        self.encoding = ""
        self.max_line_bytes = max_line_bytes
        self.query = query
        self._file: BinaryIO | None = None
        self._identity: tuple[int, int, int] | None = None
        self._position = offset
        self._record_start = offset
        self._read_position = offset
        self._buffer = bytearray()
        self._preview = bytearray()
        self._pending = 0
        self._ready: deque[LogRecord] = deque()
        self._events: deque[str] = deque()
        self._anchors: list[tuple[int, bytes]] = []
        self._unit = 1
        self._delimiter = b"\n"
        self._encoding_pending = False
        self._closed = False
        self._reset_event: str | None = None

    @property
    def offset(self) -> int:
        return self._record_start if self._pending else self._position

    @property
    def pending_bytes(self) -> int:
        return self._pending + len(self._buffer)

    def __enter__(self) -> "LogFollower":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
        self._closed = True

    def _configure_encoding(self, stream: BinaryIO) -> None:
        encoding = (
            "auto"
            if self.requested_encoding == "auto"
            else codecs.lookup(self.requested_encoding).name
        )
        if encoding in ("auto", "utf-16", "utf-32"):
            position = stream.tell()
            stream.seek(0)
            sample = stream.read(65536)
            stream.seek(position)
            boms = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\0\0", b"\0\0\xfe\xff")
            self._encoding_pending = not sample or any(
                len(sample) < len(bom) and bom.startswith(sample) for bom in boms
            )
            if self._encoding_pending:
                # A newly rotated file may still be empty, or its BOM may be
                # written in several calls. Retain bytes until detection is safe.
                self.encoding = "utf-8"
                return
            detected = detect_encoding_sample(sample)
            if encoding != "auto" and not detected.startswith(encoding + "-"):
                raise ValueError("UTF-16/32 without an explicit endianness requires a BOM")
            encoding = detected
        self.encoding = encoding
        self._encoding_pending = False
        self._unit = (
            4
            if self.encoding.startswith("utf-32-")
            else 2
            if self.encoding.startswith("utf-16-")
            else 1
        )
        self._delimiter = "\n".encode("utf-8" if self.encoding == "utf-8-sig" else self.encoding)
        if self._unit == 1 and self._delimiter != b"\n":
            raise ValueError("Encoding does not use a supported newline representation")
        if self._position % self._unit:
            raise ValueError("Initial log offset is not aligned to its encoding")

    def _open(self, reset: bool = False) -> bool:
        try:
            stream = _open_shared(self.path)
        except FileNotFoundError:
            if not self._events or self._events[-1] != "waiting for log file":
                self._events.append("waiting for log file")
            return False
        try:
            stat = os.fstat(stream.fileno())
            if reset:
                self._position = self._record_start = self._read_position = 0
            if self._position > stat.st_size:
                raise ValueError("Initial log offset is outside the file")
            self._configure_encoding(stream)
            stream.seek(self._position)
            self._file = stream
            self._identity = file_identity(stat)
            self._capture_anchors()
            return True
        except Exception:
            stream.close()
            self._file = None
            raise

    def _capture_anchors(self) -> None:
        if self._file is None:
            return
        position = self._file.tell()
        self._anchors = []
        for offset, length in ((0, min(64, position)), (max(0, position - 64), min(64, position))):
            if length:
                self._file.seek(offset)
                self._anchors.append((offset, self._file.read(length)))
        self._file.seek(position)

    def _rewritten(self) -> bool:
        if self._file is None:
            return False
        position = self._file.tell()
        changed = os.fstat(self._file.fileno()).st_size < self._read_position
        if not changed:
            for offset, expected in self._anchors:
                self._file.seek(offset)
                if self._file.read(len(expected)) != expected:
                    changed = True
                    break
        self._file.seek(position)
        return changed

    def _finish_record(self, complete: bool) -> None:
        raw = bytes(self._preview)
        text = raw.decode(self.encoding, errors="replace").rstrip("\r\n")
        if self._record_start == 0:
            text = text.removeprefix("\ufeff")
        try:
            level = parse_level(text, self.query)
            timestamp = parse_timestamp(text, self.query)
        except (TimeoutError, ValueError) as exc:
            self._events.append(
                f"Metadata parsing failed at offset 0x{self._record_start:X}: {exc}"
            )
            level, timestamp = "UNKNOWN", None
        record = LogRecord(
            self._record_start,
            self._position,
            text,
            level,
            timestamp,
            self._pending > self.max_line_bytes,
            complete,
        )
        self._ready.append(record)
        self._preview.clear()
        self._pending = 0
        self._record_start = self._position

    def _consume(self, limit: int) -> None:
        while self._buffer and len(self._ready) < limit:
            found = self._buffer.find(self._delimiter)
            while found >= 0 and (self._position + found) % self._unit:
                found = self._buffer.find(self._delimiter, found + 1)
            if found >= 0:
                length = found + len(self._delimiter)
            else:
                # Keep enough bytes for a delimiter split across the next read.
                length = max(0, len(self._buffer) - len(self._delimiter) + 1)
                length -= length % self._unit
                if not length:
                    break
            self._preview.extend(
                self._buffer[: min(length, max(0, self.max_line_bytes - len(self._preview)))]
            )
            self._pending += length
            self._position += length
            del self._buffer[:length]
            if found >= 0:
                self._finish_record(True)

    def _reset_generation(self, event: str) -> None:
        if self._pending:
            self._finish_record(False)
        self._buffer.clear()
        self._preview.clear()
        self._pending = 0
        if self._file is not None:
            self._file.close()
        self._file = None
        self._position = self._record_start = self._read_position = 0
        self._events.append(event)
        self._open(reset=True)

    def poll(
        self,
        limit: int = 500,
        cancel: Event | None = None,
        max_bytes: int = 1024 * 1024,
    ) -> FollowBatch:
        if self._closed:
            raise RuntimeError("Log follower is closed")
        if not 1 <= limit <= 10000 or not 1 <= max_bytes <= 16 * 1024 * 1024:
            raise ValueError("Follow limit must be 1–10000; byte budget must be 1–16777216")
        if cancel and cancel.is_set():
            raise CancelledError("Log follow cancelled")
        if self._file is None and not self._open():
            events = list(self._events)
            self._events.clear()
            return FollowBatch([], events, self.offset, self.pending_bytes)
        if self._rewritten():
            self._reset_event = "log truncated or rewritten; restarted from offset 0"
        consumed = 0
        while self._file is not None and len(self._ready) < limit:
            if cancel and cancel.is_set():
                self._capture_anchors()
                raise CancelledError("Log follow cancelled; completed records retained")
            if self._encoding_pending:
                self._configure_encoding(self._file)
            if not self._encoding_pending:
                self._consume(limit)
            if len(self._ready) >= limit or consumed >= max_bytes:
                break
            if self._reset_event:
                if self._buffer:
                    self._preview.extend(self._buffer[: self.max_line_bytes - len(self._preview)])
                    self._pending += len(self._buffer)
                    self._position += len(self._buffer)
                    self._buffer.clear()
                self._reset_generation(self._reset_event)
                self._reset_event = None
                if self._ready:
                    break
                continue
            raw = self._file.read(min(65536, max_bytes - consumed))
            if raw:
                self._buffer.extend(raw)
                self._read_position += len(raw)
                consumed += len(raw)
                continue
            try:
                identity = file_identity(self.path.stat())
            except FileNotFoundError:
                self._events.append("log path temporarily missing; retained old file")
                break
            if identity != self._identity:
                # Flush a final incomplete code unit as part of the old generation.
                if self._buffer:
                    self._preview.extend(self._buffer[: self.max_line_bytes - len(self._preview)])
                    self._pending += len(self._buffer)
                    self._position += len(self._buffer)
                    self._buffer.clear()
                self._reset_generation("log rotated or replaced; following new file")
                if self._ready:
                    break
                continue
            break
        self._capture_anchors()
        if cancel and cancel.is_set():
            raise CancelledError("Log follow cancelled; completed records retained")
        records = [self._ready.popleft() for _ in range(min(limit, len(self._ready)))]
        events = list(self._events)
        self._events.clear()
        return FollowBatch(records, events, self.offset, self.pending_bytes)
