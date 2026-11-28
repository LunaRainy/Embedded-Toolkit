"""Streaming checksums and parameterized CRC, using bounded input chunks."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from embedded_toolkit.core.files import CancelledError, check_range


@dataclass(frozen=True)
class CRCParameters:
    width: int
    polynomial: int
    init: int
    refin: bool
    refout: bool
    xorout: int

    def validate(self) -> None:
        if not 1 <= self.width <= 64:
            raise ValueError("CRC width must be between 1 and 64")
        maximum = (1 << self.width) - 1
        if not 1 <= self.polynomial <= maximum:
            raise ValueError("CRC polynomial must be nonzero and fit the width (omit leading term)")
        if not 0 <= self.init <= maximum or not 0 <= self.xorout <= maximum:
            raise ValueError("CRC init/xorout exceeds the configured width")


ALGORITHMS: dict[str, CRCParameters] = {
    "CRC-8/SMBUS": CRCParameters(8, 0x07, 0, False, False, 0),
    "CRC-16/ARC": CRCParameters(16, 0x8005, 0, True, True, 0),
    "CRC-16/MODBUS": CRCParameters(16, 0x8005, 0xFFFF, True, True, 0),
    "CRC-16/IBM-3740": CRCParameters(16, 0x1021, 0xFFFF, False, False, 0),
    "CRC-16/XMODEM": CRCParameters(16, 0x1021, 0, False, False, 0),
    "CRC-32/ISO-HDLC": CRCParameters(32, 0x04C11DB7, 0xFFFFFFFF, True, True, 0xFFFFFFFF),
    "CRC-32/MPEG-2": CRCParameters(32, 0x04C11DB7, 0xFFFFFFFF, False, False, 0),
}
HASHES = ("MD5", "SHA-1", "SHA-256", "SHA-512")
CHECKSUMS = ("XOR8", "SUM8", "SUM16")
ALL_ALGORITHMS = (*CHECKSUMS, *ALGORITHMS, *HASHES)


def reflect(value: int, width: int) -> int:
    result = 0
    for _ in range(width):
        result = (result << 1) | (value & 1)
        value >>= 1
    return result


class CRC:
    """MSB-first reference recurrence; byte reflection handles reflected variants.

    The register is kept in a single canonical orientation, so RefOut is applied
    exactly once at finalization, independently of RefIn. Table updates accelerate
    widths of at least eight; smaller CRCs use the same bit recurrence.
    """

    def __init__(self, parameters: CRCParameters):
        parameters.validate()
        self.parameters = parameters
        self.mask = (1 << parameters.width) - 1
        self.value = parameters.init
        self.table: list[int] = []
        if parameters.width >= 8:
            top = 1 << (parameters.width - 1)
            for byte in range(256):
                value = byte << (parameters.width - 8)
                for _ in range(8):
                    value = (
                        (value << 1) ^ (parameters.polynomial if value & top else 0)
                    ) & self.mask
                self.table.append(value)

    def update(self, data: bytes) -> None:
        p = self.parameters
        value = self.value
        if p.refin:
            data = data.translate(REFLECTION_TABLE)
        if p.width >= 8:
            shift = p.width - 8
            for byte in data:
                value = ((value << 8) ^ self.table[((value >> shift) ^ byte) & 0xFF]) & self.mask
        else:
            top = 1 << (p.width - 1)
            for byte in data:
                for bit in range(7, -1, -1):
                    feedback = bool(value & top) ^ bool(byte & (1 << bit))
                    value = ((value << 1) ^ (p.polynomial if feedback else 0)) & self.mask
        self.value = value

    def digest(self) -> int:
        p = self.parameters
        value = reflect(self.value, p.width) if p.refout else self.value
        return value ^ p.xorout


REFLECTION_TABLE = bytes(reflect(value, 8) for value in range(256))


class Calculator:
    def __init__(self, algorithm: str, parameters: CRCParameters | None = None):
        self.algorithm = algorithm
        self.crc = None
        self.hash = None
        self.value = 0
        if algorithm == "Custom CRC":
            if parameters is None:
                raise ValueError("Custom CRC parameters are required")
            self.crc = CRC(parameters)
            self.width = parameters.width
        elif algorithm in ALGORITHMS:
            self.crc = CRC(ALGORITHMS[algorithm])
            self.width = ALGORITHMS[algorithm].width
        elif algorithm in HASHES:
            self.hash = hashlib.new(algorithm.replace("-", "").lower())
            self.width = self.hash.digest_size * 8
        elif algorithm in CHECKSUMS:
            self.width = 16 if algorithm == "SUM16" else 8
        else:
            raise ValueError(f"Unknown checksum algorithm: {algorithm}")

    def update(self, data: bytes) -> None:
        if self.crc is not None:
            self.crc.update(data)
        elif self.hash is not None:
            self.hash.update(data)
        elif self.algorithm == "XOR8":
            for byte in data:
                self.value ^= byte
        else:
            self.value = (self.value + sum(data)) & ((1 << self.width) - 1)

    def digest(self) -> str:
        if self.hash is not None:
            return self.hash.hexdigest().upper()
        value = self.crc.digest() if self.crc is not None else self.value
        return f"{value:0{(self.width + 3) // 4}X}"


def checksum(data: bytes, algorithm: str, parameters: CRCParameters | None = None) -> str:
    calculator = Calculator(algorithm, parameters)
    calculator.update(data)
    return calculator.digest()


def checksum_file(
    path: str | Path,
    algorithm: str,
    offset: int = 0,
    length: int | None = None,
    parameters: CRCParameters | None = None,
    cancel: Event | None = None,
    progress: Callable[[int], None] | None = None,
) -> str:
    calculator = Calculator(algorithm, parameters)
    with Path(path).open("rb") as stream:
        offset, length = check_range(Path(path).stat().st_size, offset, length)
        stream.seek(offset)
        remaining = length
        while remaining:
            if cancel is not None and cancel.is_set():
                raise CancelledError("Checksum calculation cancelled")
            data = stream.read(min(65536, remaining))
            if not data:
                raise OSError(f"Unexpected EOF at offset {stream.tell()}")
            calculator.update(data)
            remaining -= len(data)
            if progress is not None:
                progress((length - remaining) * 100 // length)
    if cancel is not None and cancel.is_set():
        raise CancelledError("Checksum calculation cancelled")
    return calculator.digest()
