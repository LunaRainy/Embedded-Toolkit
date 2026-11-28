"""Offline serial transport. Device I/O runs on a dedicated Python thread.

Only display records may be evicted. Explicit raw logging is performed before
enqueueing display records, and the live consumer receives every RX block.
"""

import codecs
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import serial
from serial.tools import list_ports


@dataclass
class SerialConfig:
    port: str
    baudrate: int = 115200
    bytesize: int = 8
    stopbits: float = 1
    parity: str = "N"
    rtscts: bool = False
    xonxoff: bool = False
    dtr: bool = True
    rts: bool = True
    auto_reconnect: bool = False
    display_limit: int = 100000

    def validate(self) -> None:
        if not self.port or ("://" in self.port and self.port != "loop://"):
            raise ValueError(
                "Only local serial ports and the explicit loop:// test backend are allowed"
            )
        if self.baudrate <= 0 or self.bytesize not in (5, 6, 7, 8):
            raise ValueError("Baud rate must be positive; data bits must be 5–8")
        if self.stopbits not in (1, 1.5, 2) or self.parity not in ("N", "O", "E", "M", "S"):
            raise ValueError("Invalid stop bits or parity (N/O/E/M/S)")
        if not 1 <= self.display_limit <= 1000000:
            raise ValueError("Display record limit must be 1–1000000")


@dataclass(frozen=True)
class SerialRecord:
    timestamp: float
    direction: str
    data: bytes


def scan_ports() -> list[dict[str, str]]:
    return [
        {
            "port": item.device,
            "description": item.description,
            "vid": f"{item.vid:04X}" if item.vid is not None else "",
            "pid": f"{item.pid:04X}" if item.pid is not None else "",
        }
        for item in list_ports.comports()
    ]


def encode_send(text: str, mode: str, encoding: str = "utf-8", ending: str = "") -> bytes:
    if mode == "HEX":
        try:
            data = bytes.fromhex(text)
        except ValueError as exc:
            raise ValueError(f"Invalid HEX transmit data: {exc}") from exc
    else:
        codec = "ascii" if mode == "ASCII" else encoding
        codecs.lookup(codec)
        data = text.encode(codec, errors="strict")
    endings = {"": b"", "CR": b"\r", "LF": b"\n", "CRLF": b"\r\n"}
    if ending not in endings:
        raise ValueError("Line ending must be empty, CR, LF or CRLF")
    return data + endings[ending]


class SerialService:
    def __init__(
        self,
        config: SerialConfig,
        on_receive: Callable[[bytes], None] | None = None,
        factory: Callable[..., Any] = serial.serial_for_url,
    ):
        config.validate()
        self.config = config
        self.on_receive = on_receive
        self.factory = factory
        self._stop = threading.Event()
        self._file_cancel = threading.Event()
        self._lock = threading.Lock()
        self._records: deque[SerialRecord] = deque(maxlen=config.display_limit)
        self._display_bytes = 0
        self._commands: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1024)
        self._thread: threading.Thread | None = None
        self._raw: Any = None
        self._port: Any = None
        self.connected = False
        self.last_error = ""
        self.tx_bytes = 0
        self.rx_bytes = 0
        self.file_sent = 0
        self.file_size = 0
        self.evicted_records = 0
        self.started_at = time.monotonic()
        self._rates: deque[tuple[float, str, int]] = deque()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def stats(self) -> dict[str, float | int]:
        now = time.monotonic()
        elapsed = min(max(now - self.started_at, 0.001), 1.0)
        with self._lock:
            while self._rates and self._rates[0][0] < now - 1:
                self._rates.popleft()
            tx_rate = (
                sum(count for _, direction, count in self._rates if direction == "TX") / elapsed
            )
            rx_rate = (
                sum(count for _, direction, count in self._rates if direction == "RX") / elapsed
            )
        return {
            "tx_bytes": self.tx_bytes,
            "rx_bytes": self.rx_bytes,
            "tx_rate": tx_rate,
            "rx_rate": rx_rate,
            "evicted_records": self.evicted_records,
        }

    def start(self) -> None:
        if self.running:
            raise RuntimeError("Serial service is already running")
        self._stop.clear()
        self.started_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="serial-io", daemon=False)
        self._thread.start()

    def send(self, data: bytes) -> None:
        if not self.connected:
            raise RuntimeError("Serial port is disconnected")
        if len(data) > 1024 * 1024:
            raise ValueError("Transmit blocks are limited to 1 MiB; use send_file for large files")
        self._commands.put_nowait(("send", bytes(data)))

    def send_file(self, path: str | Path) -> None:
        if not self.connected:
            raise RuntimeError("Serial port is disconnected")
        self._commands.put_nowait(("file", Path(path)))

    def cancel_file(self) -> None:
        self._file_cancel.set()

    def set_lines(self, dtr: bool, rts: bool) -> None:
        if not self.connected:
            raise RuntimeError("Serial port is disconnected")
        self._commands.put_nowait(("lines", (dtr, rts)))

    def start_recording(self, path: str | Path) -> None:
        # Exclusive creation prevents silently overwriting an existing recording.
        with self._lock:
            if self._raw is not None:
                raise RuntimeError("Raw recording is already active")
            self._raw = Path(path).open("xb")

    def stop_recording(self) -> None:
        with self._lock:
            if self._raw is not None:
                self._raw.close()
                self._raw = None

    def drain(self, limit: int = 1000, max_bytes: int = 65536) -> list[SerialRecord]:
        if limit < 0:
            raise ValueError("Drain limit cannot be negative")
        with self._lock:
            output: list[SerialRecord] = []
            size = 0
            while self._records and len(output) < limit and size < max_bytes:
                record = self._records.popleft()
                output.append(record)
                size += len(record.data)
                self._display_bytes -= len(record.data)
            return output

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise RuntimeError("Serial worker did not stop within the timeout")
        self.stop_recording()

    def _record(self, direction: str, data: bytes) -> None:
        with self._lock:
            now = time.monotonic()
            while self._rates and self._rates[0][0] < now - 1:
                self._rates.popleft()
            self._rates.append((now, direction, len(data)))
            if direction == "RX" and self._raw is not None:
                self._raw.write(data)
                self._raw.flush()
            while self._records and (
                len(self._records) == self._records.maxlen
                or self._display_bytes + len(data) > 16 * 1024 * 1024
            ):
                self._display_bytes -= len(self._records.popleft().data)
                self.evicted_records += 1
            self._records.append(SerialRecord(time.time(), direction, data))
            self._display_bytes += len(data)
        if direction == "RX" and self.on_receive is not None:
            self.on_receive(data)

    def _write(self, data: bytes) -> None:
        count = self._port.write(data)
        if count != len(data):
            raise OSError(f"Incomplete serial write: {count}/{len(data)} bytes")
        self.tx_bytes += count
        self._record("TX", data)

    def _session(self) -> None:
        self._port = self.factory(
            self.config.port,
            baudrate=self.config.baudrate,
            bytesize=self.config.bytesize,
            stopbits=self.config.stopbits,
            parity=self.config.parity,
            rtscts=self.config.rtscts,
            xonxoff=self.config.xonxoff,
            timeout=0.002,
            write_timeout=0.5,
        )
        self._port.dtr = self.config.dtr
        self._port.rts = self.config.rts
        self.connected = True
        self.last_error = ""
        pending_file = None
        try:
            while not self._stop.is_set():
                waiting = self._port.in_waiting
                # Do not spend a read timeout waiting for a response before each
                # file block; full-duplex transmission must run at device speed.
                read_size = (
                    waiting if pending_file or not self._commands.empty() else max(waiting, 1)
                )
                data = self._port.read(min(read_size, 65536))
                if data:
                    self.rx_bytes += len(data)
                    self._record("RX", data)
                if pending_file is not None:
                    # Keep each write below 200 ms even at low configured baud rates.
                    block_size = max(1, min(4096, self.config.baudrate // 50))
                    block = b"" if self._file_cancel.is_set() else pending_file.read(block_size)
                    if block:
                        self._write(block)
                        self.file_sent += len(block)
                    else:
                        pending_file.close()
                        pending_file = None
                try:
                    command, payload = self._commands.get_nowait()
                except queue.Empty:
                    continue
                if command == "send":
                    self._write(payload)
                elif command == "file":
                    if pending_file is not None:
                        pending_file.close()
                    pending_file = payload.open("rb")
                    self.file_size = payload.stat().st_size
                    self.file_sent = 0
                    self._file_cancel.clear()
                elif command == "lines":
                    self._port.dtr, self._port.rts = payload
        finally:
            if pending_file is not None:
                pending_file.close()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._session()
            except Exception as exc:  # Device boundary: always expose the error to GUI.
                self.last_error = f"{type(exc).__name__}: {exc}"
            finally:
                self.connected = False
                if self._port is not None:
                    try:
                        self._port.close()
                    except Exception as exc:
                        self.last_error = f"Serial close failed: {type(exc).__name__}: {exc}"
                    self._port = None
            if not self.config.auto_reconnect:
                break
            # Stale queued transmissions must not be replayed on another connection.
            while not self._commands.empty():
                self._commands.get_nowait()
            self._stop.wait(1)
