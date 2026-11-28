import hashlib
import threading
import zlib

import pytest

from embedded_toolkit.core.checksum import (
    ALGORITHMS,
    CRC,
    Calculator,
    CRCParameters,
    checksum,
    checksum_file,
)
from embedded_toolkit.core.files import CancelledError

VECTORS = {
    "CRC-8/SMBUS": "F4",
    "CRC-16/ARC": "BB3D",
    "CRC-16/MODBUS": "4B37",
    "CRC-16/IBM-3740": "29B1",
    "CRC-16/XMODEM": "31C3",
    "CRC-32/ISO-HDLC": "CBF43926",
    "CRC-32/MPEG-2": "0376E6E7",
}


@pytest.mark.parametrize("name,expected", VECTORS.items())
def test_standard_vectors(name, expected):
    assert checksum(b"123456789", name) == expected
    instance = CRC(ALGORITHMS[name])
    instance.update(b"123")
    instance.update(b"456789")
    assert f"{instance.digest():0{ALGORITHMS[name].width // 4}X}" == expected
    assert instance.digest() == instance.digest()


def reference_crc(data, p):
    """Independent LSB-first recurrence for reflected CRCs; MSB for others."""
    mask = (1 << p.width) - 1
    polynomial = int(f"{p.polynomial:0{p.width}b}"[::-1], 2) if p.refin else p.polynomial
    value = p.init
    if p.refin:
        value = int(f"{value:0{p.width}b}"[::-1], 2)
    for byte in data:
        for index in range(8):
            bit = (byte >> (index if p.refin else 7 - index)) & 1
            if p.refin:
                feedback = (value & 1) ^ bit
                value = (value >> 1) ^ (polynomial if feedback else 0)
            else:
                feedback = ((value >> (p.width - 1)) & 1) ^ bit
                value = ((value << 1) ^ (polynomial if feedback else 0)) & mask
    if p.refin != p.refout:
        value = int(f"{value:0{p.width}b}"[::-1], 2)
    return value ^ p.xorout


@pytest.mark.parametrize(
    "width,poly",
    [(3, 3), (7, 0x09), (8, 7), (16, 0x1021), (32, 0x04C11DB7), (64, 0x42F0E1EBA9EA3693)],
)
@pytest.mark.parametrize(
    "refin,refout", [(False, False), (True, True), (True, False), (False, True)]
)
def test_custom_crc_independent_reference(width, poly, refin, refout):
    parameters = CRCParameters(width, poly, (1 << width) - 1, refin, refout, 1)
    data = bytes(range(256))
    assert int(checksum(data, "Custom CRC", parameters), 16) == reference_crc(data, parameters)


def test_crc32_crosscheck_zlib():
    data = bytes(range(256)) * 12
    assert int(checksum(data, "CRC-32/ISO-HDLC"), 16) == zlib.crc32(data)


@pytest.mark.parametrize("name", ["MD5", "SHA-1", "SHA-256", "SHA-512"])
@pytest.mark.parametrize("data", [b"", b"123456789", bytes(range(256))])
def test_hashes(name, data):
    assert (
        checksum(data, name) == hashlib.new(name.replace("-", "").lower(), data).hexdigest().upper()
    )


def test_simple_checksums():
    assert checksum(b"", "XOR8") == "00"
    assert checksum(b"\x12\x34", "XOR8") == "26"
    assert checksum(bytes([255, 1]), "SUM8") == "00"
    assert checksum(bytes([255]) * 300, "SUM16") == f"{(255 * 300) & 65535:04X}"
    calculator = Calculator("SUM8")
    calculator.update(bytes([255]))
    calculator.update(bytes([1]))
    assert calculator.digest() == "00"


@pytest.mark.parametrize(
    "p",
    [
        CRCParameters(0, 1, 0, False, False, 0),
        CRCParameters(65, 1, 0, False, False, 0),
        CRCParameters(8, 0, 0, False, False, 0),
        CRCParameters(8, 256, 0, False, False, 0),
        CRCParameters(8, 7, -1, False, False, 0),
        CRCParameters(8, 7, 0, False, False, 256),
    ],
)
def test_invalid_parameters(p):
    with pytest.raises(ValueError):
        CRC(p)


def test_invalid_algorithm():
    with pytest.raises(ValueError):
        checksum(b"", "unknown")
    with pytest.raises(ValueError):
        checksum(b"", "Custom CRC")


def test_streaming_files_range_progress_and_cancel(tmp_path):
    path = tmp_path / "input.bin"
    data = bytes(range(256)) * 1000
    path.write_bytes(data)
    progress = []
    assert checksum_file(path, "SHA-256", 17, 140001, progress=progress.append) == checksum(
        data[17:140018], "SHA-256"
    )
    assert progress[-1] == 100
    assert progress == sorted(progress)
    assert checksum_file(path, "CRC-8/SMBUS", len(data), 0) == "00"
    with pytest.raises(ValueError):
        checksum_file(path, "MD5", -1)
    with pytest.raises(FileNotFoundError):
        checksum_file(tmp_path / "missing", "MD5")
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(CancelledError):
        checksum_file(path, "MD5", cancel=cancelled)
    with pytest.raises(CancelledError):
        checksum_file(path, "MD5", len(data), 0, cancel=cancelled)
    cancel_after_first = threading.Event()
    with pytest.raises(CancelledError):
        checksum_file(
            path, "MD5", cancel=cancel_after_first, progress=lambda _: cancel_after_first.set()
        )


def test_truncated_during_read(tmp_path, monkeypatch):
    path = tmp_path / "input.bin"
    path.write_bytes(b"abc")
    import embedded_toolkit.core.checksum as module

    monkeypatch.setattr(module, "check_range", lambda *_: (0, 100))
    with pytest.raises(OSError, match="EOF"):
        checksum_file(path, "MD5")
