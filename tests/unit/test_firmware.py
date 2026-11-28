import hashlib
import struct
from threading import Event

import pytest
from intelhex import IntelHex

from embedded_toolkit.core.files import CancelledError
from embedded_toolkit.core.firmware import (
    FirmwareImage,
    Segment,
    analyze_firmware,
    export_binary,
    export_hex,
    export_plan,
    file_hashes,
)


def make_elf(path, bits=32, endian="<"):
    """Generate our own licensed test ELF with .bss and a symbol table."""
    big = endian == ">"
    is64 = bits == 64
    names = b"\0.text\0.bss\0.shstrtab\0.symtab\0.strtab\0"
    ident = b"\x7fELF" + bytes([2 if is64 else 1, 2 if big else 1, 1]) + bytes(9)
    header_size, ph_size, sh_size, sym_size = (64, 56, 64, 24) if is64 else (52, 32, 40, 16)
    data = bytearray(0x200 + 6 * sh_size)
    header = struct.pack(
        endian + ("HHIQQQIHHHHHH" if is64 else "HHIIIIIHHHHHH"),
        2,
        243 if is64 else 40,
        1,
        0x20000000,
        header_size,
        0x200,
        0,
        header_size,
        ph_size,
        1,
        sh_size,
        6,
        3,
    )
    data[: len(ident + header)] = ident + header
    if is64:
        ph = struct.pack(endian + "IIQQQQQQ", 1, 5, 0x100, 0x20000000, 0x08000000, 4, 20, 4)
    else:
        ph = struct.pack(endian + "IIIIIIII", 1, 0x100, 0x20000000, 0x08000000, 4, 20, 5, 4)
    data[header_size : header_size + ph_size] = ph
    data[0x100:0x104] = b"TEST"
    data[0x110 : 0x110 + len(names)] = names
    symbol = (
        struct.pack(endian + "IBBHQQ", 1, 0x12, 0, 1, 0x20000000, 4)
        if is64
        else struct.pack(endian + "IIIBBH", 1, 0x20000000, 4, 0x12, 0, 1)
    )
    data[0x180 + sym_size : 0x180 + 2 * sym_size] = symbol
    data[0x1C0:0x1C6] = b"\0main\0"
    sections = [
        (0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
        (1, 1, 6, 0x20000000, 0x100, 4, 0, 0, 4, 0),
        (7, 8, 3, 0x20000004, 0x104, 16, 0, 0, 4, 0),
        (12, 3, 0, 0, 0x110, len(names), 0, 0, 1, 0),
        (22, 2, 0, 0, 0x180, sym_size * 2, 5, 1, 4, sym_size),
        (30, 3, 0, 0, 0x1C0, 6, 0, 0, 1, 0),
    ]
    for index, section in enumerate(sections):
        packed = struct.pack(endian + ("IIQQQQIIQQ" if is64 else "IIIIIIIIII"), *section)
        data[0x200 + index * sh_size : 0x200 + (index + 1) * sh_size] = packed
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("bits,endian", [(32, "<"), (32, ">"), (64, "<"), (64, ">")])
def test_elf_metadata_and_nobits(tmp_path, bits, endian):
    path = make_elf(tmp_path / "test.elf", bits, endian)
    image = FirmwareImage.open(path)
    assert image.format == f"ELF{bits}"
    assert image.metadata["endianness"] == ("little" if endian == "<" else "big")
    assert image.metadata["architecture"] == ("RISC-V" if bits == 64 else "ARM")
    assert image.metadata["entry"] == 0x20000000
    bss = next(s for s in image.sections if s["name"] == ".bss")
    assert (bss["file_size"], bss["memory_size"]) == (0, 16)
    symtab = next(s for s in image.sections if s["name"] == ".symtab")
    assert symtab["file_size"] > 0
    assert symtab["section_size"] == symtab["file_size"]
    assert symtab["memory_size"] == 0
    assert image.symbols[1]["name"] == "main"
    assert image.address_range() == (0x08000000, 0x08000004)
    assert image.address_range("virtual") == (0x20000000, 0x20000004)
    export_binary(image, tmp_path / "physical.bin")
    assert (tmp_path / "physical.bin").read_bytes() == b"TEST"
    export_binary(image, tmp_path / "virtual.bin", address_type="virtual")
    assert (tmp_path / "virtual.bin").read_bytes() == b"TEST"
    export_hex(image, tmp_path / "out.hex", address_type="virtual")
    assert IntelHex(str(tmp_path / "out.hex"))[0x20000000] == ord("T")
    with pytest.raises(ValueError, match="symbol count"):
        FirmwareImage.open(path, max_symbols=0)


def test_bin_unknown_address_and_hashes(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"123456789")
    image = FirmwareImage.open(path)
    assert image.address_range() is None
    with pytest.raises(ValueError, match="No known"):
        export_plan(image)
    stats = analyze_firmware(path, 0x8000000)
    assert stats["size"] == 9
    assert stats["hashes"]["crc32"] == "CBF43926"
    assert stats["hashes"]["sha256"] == hashlib.sha256(b"123456789").hexdigest()
    assert stats["physical_range"] == (0x8000000, 0x8000009)
    with pytest.raises(ValueError, match="Address type"):
        image.address_range("automatic")
    with pytest.raises(ValueError, match="unsigned"):
        FirmwareImage.open(path, -1)
    with pytest.raises(ValueError, match="overflows"):
        FirmwareImage.open(path, (1 << 64) - 1)


def test_hex_sparse_roundtrip_and_boundary(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(bytes(range(40)))
    image = FirmwareImage.open(source, 0xFFF8)
    export_hex(image, tmp_path / "out.hex")
    parsed = FirmwareImage.open(tmp_path / "out.hex")
    assert parsed.format == "HEX"
    export_binary(parsed, tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == source.read_bytes()
    sparse = IntelHex()
    sparse[0x100] = 1
    sparse[0x110] = 2
    sparse.write_hex_file(str(tmp_path / "sparse.hex"))
    parsed = FirmwareImage.open(tmp_path / "sparse.hex")
    export_binary(parsed, tmp_path / "filled.bin", 0x100, 0x112, fill=0xA5)
    assert (tmp_path / "filled.bin").read_bytes() == b"\1" + b"\xa5" * 15 + b"\2\xa5"


@pytest.mark.parametrize(
    "kwargs", [dict(start=-1), dict(end=0), dict(end=1 << 65), dict(fill=256), dict(max_size=1)]
)
def test_export_plan_validation(tmp_path, kwargs):
    path = tmp_path / "data.bin"
    path.write_bytes(b"abc")
    with pytest.raises(ValueError):
        export_plan(FirmwareImage.open(path, 0), **kwargs)


def test_overlap_source_protection_and_cancellation(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"abc")
    image = FirmwareImage.open(path, 0)
    with pytest.raises(ValueError, match="source"):
        export_binary(image, path, overwrite=True)
    with pytest.raises(ValueError, match="source"):
        export_hex(image, path, overwrite=True)
    image.segments.append(Segment(1, 1, 0, 1, 1))
    with pytest.raises(ValueError, match="Overlapping"):
        export_plan(image)
    cancel = Event()
    cancel.set()
    with pytest.raises(CancelledError):
        file_hashes(path, cancel=cancel)
    with pytest.raises(CancelledError):
        FirmwareImage.open(path, cancel=cancel)
    image = FirmwareImage.open(path, 0)
    with pytest.raises(CancelledError):
        export_binary(image, tmp_path / "cancel.bin", cancel=cancel)
    with pytest.raises(CancelledError):
        export_hex(image, tmp_path / "cancel.hex", cancel=cancel)
    assert not (tmp_path / "cancel.bin").exists()
    assert not (tmp_path / "cancel.hex").exists()


def test_corrupt_and_empty_files(tmp_path):
    path = tmp_path / "empty.bin"
    path.touch()
    assert FirmwareImage.open(path, 0).address_range() is None
    assert file_hashes(path)["crc32"] == "00000000"
    path = tmp_path / "bad.elf"
    path.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="magic"):
        FirmwareImage.open(path)
    path = tmp_path / "bad.hex"
    path.write_text(":00000001FE\n")
    with pytest.raises(Exception, match="checksum"):
        FirmwareImage.open(path)


def test_elf_file_bounds(tmp_path):
    path = make_elf(tmp_path / "test.elf")
    data = bytearray(path.read_bytes())
    struct.pack_into("<I", data, 52 + 4, len(data) + 1)
    path.write_bytes(data)
    with pytest.raises(ValueError, match="PT_LOAD"):
        FirmwareImage.open(path)


def test_hex_address_limit_and_source_truncation(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"abc")
    image = FirmwareImage.open(path, 1 << 32)
    with pytest.raises(ValueError, match="32-bit"):
        export_hex(image, tmp_path / "huge.hex")
    image = FirmwareImage.open(path, 0)
    path.write_bytes(b"a")
    with pytest.raises(ValueError, match="truncated"):
        export_binary(image, tmp_path / "out.bin")
    with pytest.raises(ValueError, match="truncated"):
        export_hex(image, tmp_path / "out.hex")
    assert not (tmp_path / "out.bin").exists()


def test_hex_range_export_preserves_sparse_addresses(tmp_path):
    original = IntelHex()
    original[0x100] = 1
    original[0x101] = 2
    original[0x110] = 3
    original[0x120] = 4
    original.write_hex_file(str(tmp_path / "source.hex"))
    image = FirmwareImage.open(tmp_path / "source.hex")
    export_hex(image, tmp_path / "range.hex", start=0x101, end=0x111)
    result = IntelHex(str(tmp_path / "range.hex"))
    assert result.addresses() == [0x101, 0x110]
    assert result[0x101] == 2
    assert result[0x110] == 3
