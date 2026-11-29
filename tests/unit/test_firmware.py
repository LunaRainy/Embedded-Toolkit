import hashlib
import os
import struct
import zlib
from dataclasses import replace
from threading import Event

import pytest
from intelhex import IntelHex

from embedded_toolkit.core.files import CancelledError
from embedded_toolkit.core.firmware import (
    FirmwareImage,
    ParserLimits,
    Segment,
    analyze_firmware,
    analyze_image,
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


def hex_record(kind, payload=b"", address=0):
    data = bytes([len(payload)]) + address.to_bytes(2, "big") + bytes([kind]) + payload
    return ":" + (data + bytes([-sum(data) & 255])).hex().upper() + "\n"


def elf_section(path, index, **fields):
    offsets = {
        name: position * 4
        for position, name in enumerate(
            (
                "name",
                "type",
                "flags",
                "address",
                "offset",
                "size",
                "link",
                "info",
                "align",
                "entsize",
            )
        )
    }
    data = bytearray(path.read_bytes())
    for name, value in fields.items():
        struct.pack_into("<I", data, 0x200 + index * 40 + offsets[name], value)
    path.write_bytes(data)


def compressed_section(path, index, payload, *, declared=None, kind=1, extra=b""):
    original = bytearray(path.read_bytes())
    record = struct.pack("<III", kind, len(payload) if declared is None else declared, 1)
    record += zlib.compress(payload) + extra
    offset = len(original)
    path.write_bytes(original + record)
    elf_section(path, index, flags=0x800, offset=offset, size=len(record))


@pytest.mark.parametrize("address_record", [2, 4])
@pytest.mark.parametrize("start_record", [None, 3, 5])
def test_streaming_hex_matches_intelhex_reference(tmp_path, address_record, start_record):
    path = tmp_path / "reference.hex"
    records = hex_record(address_record, b"\x00\x01")
    records += hex_record(0, b"abc", 0xFFFD)
    records += hex_record(0, b"z", 2)  # Out-of-order records remain legal.
    if start_record is not None:
        records += hex_record(start_record, b"\x00\x01\x00\x02")
    path.write_text(records + hex_record(1))
    reference = IntelHex(str(path))
    image = FirmwareImage.open(path)
    assert image.metadata["start_address"] == reference.start_addr
    actual = {
        segment.physical + index: byte
        for segment in image.segments
        for index, byte in enumerate(segment.data)
    }
    expected = {key: value for key, value in reference.todict().items() if key != "start_addr"}
    assert actual == expected


def test_hex_empty_eof_and_contiguous_chunk_boundaries(tmp_path, monkeypatch):
    from embedded_toolkit.core import firmware

    path = tmp_path / "empty.hex"
    path.write_text(hex_record(0) + hex_record(1) + "\n")
    assert FirmwareImage.open(path).segments == []
    assert IntelHex(str(path)).segments() == []
    path.write_text(hex_record(0, b"abc") + hex_record(0, b"def", 3) + hex_record(1))
    monkeypatch.setattr(firmware, "CHUNK", 4)
    image = FirmwareImage.open(path)
    assert [segment.data for segment in image.segments] == [b"abc", b"def"]


@pytest.mark.parametrize(
    "text,reason",
    [
        ("x\n", "marker"),
        (":X\n", "hexadecimal"),
        (":0000\n", "byte count"),
        (":00000001FE\n", "checksum"),
        (hex_record(0, b"a"), "missing EOF"),
        (hex_record(1) + hex_record(0, b"a"), "after EOF"),
        (" " * 1025, "1024 bytes"),
        (hex_record(6), "type/length/address"),
        (hex_record(1, b"a"), "type/length/address"),
        (hex_record(2, b"a"), "type/length/address"),
        (hex_record(3, b"a"), "type/length/address"),
        (hex_record(4, b"a"), "type/length/address"),
        (hex_record(5, b"a"), "type/length/address"),
        (hex_record(1, address=1), "type/length/address"),
        (hex_record(3, bytes(4)) + hex_record(5, bytes(4)), "duplicate start"),
        (hex_record(4, b"\xff\xff") + hex_record(0, b"ab", 0xFFFF), "32-bit"),
        (hex_record(0, b"abc") + hex_record(0, b"bc", 1) + hex_record(1), "overlapping"),
        (hex_record(0, b"a") + hex_record(0, b"a") + hex_record(1), "duplicate"),
    ],
)
def test_malformed_hex_reports_exact_source_location(tmp_path, text, reason):
    path = tmp_path / "bad.hex"
    path.write_text(text)
    with pytest.raises(ValueError, match=reason) as caught:
        FirmwareImage.open(path)
    assert "offset 0x" in str(caught.value)


@pytest.mark.parametrize(
    "field,value,text",
    [
        ("hex_source_bytes", 1, hex_record(1)),
        ("hex_data_bytes", 1, hex_record(0, b"ab") + hex_record(1)),
        ("hex_records", 1, hex_record(0, b"a") + hex_record(1)),
        ("hex_chunks", 1, hex_record(0, b"a") + hex_record(0, b"b", 2) + hex_record(1)),
    ],
)
def test_hex_resource_budgets_fail_before_unbounded_allocation(tmp_path, field, value, text):
    path = tmp_path / "limited.hex"
    path.write_text(text)
    with pytest.raises(ValueError, match=field):
        FirmwareImage.open(path, limits=replace(ParserLimits(), **{field: value}))
    assert FirmwareImage.open(path, limits=ParserLimits()).format == "HEX"


def test_hex_sparse_large_source_is_rejected_before_reading_records(tmp_path):
    path = tmp_path / "huge.hex"
    with path.open("wb") as stream:
        stream.write(b":")
        stream.truncate(ParserLimits().hex_source_bytes + 1)
    with pytest.raises(ValueError, match="hex_source_bytes"):
        FirmwareImage.open(path)


@pytest.mark.parametrize(
    "field",
    [
        "elf_sections",
        "elf_segments",
        "elf_table_bytes",
        "elf_symbols",
        "elf_name_bytes",
        "elf_total_name_bytes",
    ],
)
def test_elf_resource_budgets(tmp_path, field):
    path = make_elf(tmp_path / "limited.elf")
    with pytest.raises(ValueError, match="symbol count" if field == "elf_symbols" else field):
        FirmwareImage.open(path, limits=replace(ParserLimits(), **{field: 0}))


def test_invalid_trusted_parser_limits(tmp_path):
    for value in (-1, True, "1"):
        with pytest.raises(ValueError, match="ParserLimits"):
            ParserLimits(hex_records=value)
        path = tmp_path / "file.bin"
        path.touch()
        with pytest.raises(ValueError, match="max_symbols"):
            FirmwareImage.open(path, max_symbols=value)


def test_compressed_symbol_and_string_tables_are_bounded_and_supported(tmp_path, monkeypatch):
    from elftools.elf.elffile import ELFFile

    path = make_elf(tmp_path / "compressed.elf")
    original = FirmwareImage.open(path)
    raw = path.read_bytes()
    compressed_section(path, 3, raw[0x110 : 0x110 + 38])
    compressed_section(path, 4, raw[0x180:0x1A0])
    compressed_section(path, 5, raw[0x1C0:0x1C6])
    # Constructing these objects can resolve/decompress strings before limits. Do not use them.
    monkeypatch.setattr(
        ELFFile, "iter_sections", lambda *_: pytest.fail("unbounded section access")
    )
    monkeypatch.setattr(
        ELFFile, "iter_segments", lambda *_: pytest.fail("unbounded segment access")
    )
    image = FirmwareImage.open(path)
    assert image.symbols == original.symbols
    assert [s["name"] for s in image.sections] == [s["name"] for s in original.sections]


@pytest.mark.parametrize("target", [3, 4, 5])
def test_declared_decompression_bomb_is_rejected_before_zlib(tmp_path, monkeypatch, target):
    path = make_elf(tmp_path / "bomb.elf")
    compressed_section(path, target, b"", declared=1 << 31)
    monkeypatch.setattr(zlib, "decompressobj", lambda: pytest.fail("decompressed before preflight"))
    with pytest.raises(ValueError, match="elf_decompressed_section_bytes") as caught:
        FirmwareImage.open(path)
    assert "file offset 0x" in str(caught.value)
    if target != 3:
        assert (".symtab" if target == 4 else ".strtab") in str(caught.value)


def test_elf_total_decompression_budget(tmp_path):
    path = make_elf(tmp_path / "sum.elf")
    compressed_section(path, 1, b"abcd")
    compressed_section(path, 3, b"abcd")
    with pytest.raises(ValueError, match="elf_total_decompressed_bytes"):
        FirmwareImage.open(path, limits=replace(ParserLimits(), elf_total_decompressed_bytes=4))


@pytest.mark.parametrize("declared,extra", [(1, b""), (6, b"trailing")])
def test_compressed_data_size_or_trailing_data_mismatch(tmp_path, declared, extra):
    path = make_elf(tmp_path / "bad.elf")
    compressed_section(path, 5, b"\0main\0", declared=declared, extra=extra)
    with pytest.raises(ValueError, match="length/stream mismatch"):
        FirmwareImage.open(path)


def test_corrupt_compressed_string_table(tmp_path):
    path = make_elf(tmp_path / "bad.elf")
    compressed_section(path, 5, b"\0main\0")
    data = bytearray(path.read_bytes())
    data[-2:] = b"xx"
    path.write_bytes(data)
    with pytest.raises(ValueError, match="corrupt zlib"):
        FirmwareImage.open(path)


@pytest.mark.parametrize(
    "fields,reason",
    [
        ({"size": 1}, "compressed section header"),
        ({"flags": 0x802}, "ALLOC flags"),
    ],
)
def test_invalid_compressed_headers(tmp_path, fields, reason):
    path = make_elf(tmp_path / "bad.elf")
    compressed_section(path, 5, b"\0main\0")
    elf_section(path, 5, **fields)
    with pytest.raises(ValueError, match=reason):
        FirmwareImage.open(path)


def test_unknown_elf_compression_type(tmp_path):
    path = make_elf(tmp_path / "bad.elf")
    compressed_section(path, 5, b"\0main\0", kind=99)
    with pytest.raises(ValueError, match="compression type"):
        FirmwareImage.open(path)


@pytest.mark.parametrize(
    "header_offset,value,reason",
    [
        (32, 0xFFFFFF00, "section header table"),
        (46, 1, "section header table"),
        (28, 0xFFFFFF00, "program header table"),
        (42, 1, "program header table"),
        (50, 99, "string-table index"),
    ],
)
def test_elf_invalid_header_table_locations(tmp_path, header_offset, value, reason):
    path = make_elf(tmp_path / "headers.elf")
    data = bytearray(path.read_bytes())
    struct.pack_into("<H" if header_offset >= 40 else "<I", data, header_offset, value)
    path.write_bytes(data)
    with pytest.raises(ValueError, match=reason):
        FirmwareImage.open(path)


@pytest.mark.parametrize(
    "index,fields,reason",
    [
        (1, {"offset": 0xFFFFFF00}, "section exceeds file bounds"),
        (1, {"address": 0xFFFFFFFF}, "runtime address overflows"),
        (3, {"type": 1}, "not SHT_STRTAB"),
        (4, {"entsize": 1}, "entry size"),
        (4, {"size": 31}, "table length"),
        (4, {"link": 99}, "link 99"),
        (4, {"link": 1}, "link 1"),
        (1, {"name": 9999}, "string offset"),
    ],
)
def test_elf_invalid_section_and_symbol_boundaries(tmp_path, index, fields, reason):
    path = make_elf(tmp_path / "sections.elf")
    elf_section(path, index, **fields)
    with pytest.raises(ValueError, match=reason) as caught:
        FirmwareImage.open(path)
    assert "offset" in str(caught.value)


@pytest.mark.parametrize(
    "offset,value,reason",
    [
        (16, 100, "exceed runtime memory"),
        (8, 0xFFFFFFFF, "address overflows"),
        (12, 0xFFFFFFFF, "address overflows"),
    ],
)
def test_elf_load_segment_boundaries(tmp_path, offset, value, reason):
    path = make_elf(tmp_path / "load.elf")
    data = bytearray(path.read_bytes())
    struct.pack_into("<I", data, 52 + offset, value)
    path.write_bytes(data)
    with pytest.raises(ValueError, match=reason):
        FirmwareImage.open(path)


@pytest.mark.parametrize("string_kind", ["offset", "terminator"])
def test_elf_symbol_names_stay_within_the_linked_string_table(tmp_path, string_kind):
    path = make_elf(tmp_path / "strings.elf")
    data = bytearray(path.read_bytes())
    if string_kind == "offset":
        struct.pack_into("<I", data, 0x190, 9999)
    else:
        data[0x1C5] = ord("x")
    path.write_bytes(data)
    with pytest.raises(ValueError, match="string offset") as caught:
        FirmwareImage.open(path)
    assert ".symtab" in str(caught.value)


def test_elf_extended_counts_and_empty_section_table(tmp_path):
    path = make_elf(tmp_path / "extended.elf")
    data = bytearray(path.read_bytes())
    struct.pack_into("<HHH", data, 44, 0xFFFF, 40, 0)
    struct.pack_into("<H", data, 50, 0xFFFF)
    struct.pack_into("<III", data, 0x200 + 20, 6, 3, 1)
    path.write_bytes(data)
    image = FirmwareImage.open(path)
    assert len(image.sections) == 6
    assert image.sections[0]["file_size"] == 0
    assert image.symbols[1]["name"] == "main"
    path = make_elf(tmp_path / "stripped.elf")
    data = bytearray(path.read_bytes())
    struct.pack_into("<I", data, 32, 0)
    struct.pack_into("<HHH", data, 46, 0, 0, 0)
    path.write_bytes(data)
    image = FirmwareImage.open(path)
    assert image.sections == []
    assert image.symbols == []
    assert len(image.segments) == 1


def test_source_mutation_is_detected_after_parsing_and_hashing(tmp_path, monkeypatch):
    from elftools.elf.elffile import ELFFile

    path = make_elf(tmp_path / "change.elf")
    original = ELFFile.get_machine_arch

    def change_source(elf):
        path.write_bytes(path.read_bytes() + b"changed")
        return original(elf)

    monkeypatch.setattr(ELFFile, "get_machine_arch", change_source)
    with pytest.raises(ValueError, match="changed during parsing"):
        FirmwareImage.open(path)

    def change_while_hashing(value):
        path.write_bytes(path.read_bytes() + b"changed again")

    with pytest.raises(ValueError, match="changed during parsing"):
        file_hashes(path, progress=change_while_hashing)


@pytest.mark.parametrize("file_type", ["hex", "elf"])
def test_parser_cancellation_during_records_and_header_preflight(tmp_path, file_type):
    class CancelAfterChecks:
        def __init__(self, checks):
            self.checks = checks

        def is_set(self):
            self.checks -= 1
            return self.checks <= 0

    path = tmp_path / f"cancel.{file_type}"
    if file_type == "elf":
        make_elf(path)
    else:
        path.write_text(hex_record(0, b"a") + hex_record(0, b"b", 1) + hex_record(1))
    with pytest.raises(CancelledError):
        FirmwareImage.open(path, cancel=CancelAfterChecks(3))


def test_analyze_existing_image_reuses_metadata_and_rejects_changed_source(tmp_path):
    path = make_elf(tmp_path / "reuse.elf")
    image = FirmwareImage.open(path)
    metadata = analyze_image(image)
    assert metadata["sections"] is image.sections
    assert metadata["symbols"] is image.symbols
    assert metadata["metadata"] is image.metadata
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(ValueError, match="changed since parsing"):
        analyze_image(image)


@pytest.mark.parametrize("endian", ["<", ">"])
def test_elf64_compressed_string_table_headers(tmp_path, endian):
    path = make_elf(tmp_path / "compressed64.elf", 64, endian)
    data = bytearray(path.read_bytes())
    payload = struct.pack(endian + "IIQQ", 1, 0, 6, 1) + zlib.compress(b"\0main\0")
    section_header = 0x200 + 5 * 64
    struct.pack_into(endian + "Q", data, section_header + 8, 0x800)
    struct.pack_into(endian + "QQ", data, section_header + 24, len(data), len(payload))
    path.write_bytes(data + payload)
    image = FirmwareImage.open(path)
    assert image.symbols[1]["name"] == "main"


def test_hashing_detects_source_truncation_after_a_chunk(tmp_path, monkeypatch):
    from embedded_toolkit.core import firmware

    path = tmp_path / "truncate.bin"
    path.write_bytes(b"a" * 16384)
    monkeypatch.setattr(firmware, "CHUNK", 4096)

    def truncate(value):
        path.write_bytes(b"")

    with pytest.raises(ValueError, match="truncated while hashing"):
        file_hashes(path, progress=truncate)


def export_source(tmp_path, file_type):
    path = tmp_path / f"source.{file_type}"
    if file_type == "elf":
        make_elf(path)
    elif file_type == "hex":
        image = IntelHex()
        image.frombytes(b"ABCD", offset=0x100)
        image.write_hex_file(str(path))
    else:
        path.write_bytes(b"ABCD")
    return path, FirmwareImage.open(path, 0)


def mutate_source(path, mutation, parsed_version):
    original = path.read_bytes()
    if mutation == "same_length":
        changed = bytearray(original)
        changed[len(changed) // 2] ^= 1
        path.write_bytes(changed)
    elif mutation == "truncate":
        path.write_bytes(original[:-1])
    else:
        path.write_bytes(original + b"\n")
    # Ensure deterministic detection even on filesystems with coarse timestamp resolution.
    os.utime(path, ns=(parsed_version[1] + 1_000_000_000,) * 2)


@pytest.mark.parametrize("file_type", ["bin", "hex", "elf"])
@pytest.mark.parametrize("exporter", [export_binary, export_hex])
@pytest.mark.parametrize("mutation", ["same_length", "truncate", "append"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_exports_reject_source_changes_and_preserve_previous_output(
    tmp_path, file_type, exporter, mutation, when
):
    source, image = export_source(tmp_path, file_type)
    destination = tmp_path / "previous.output"
    destination.write_bytes(b"previous output must survive")
    changed = False

    def change_once(value):
        nonlocal changed
        if not changed:
            assert any(path.name.startswith(f".{destination.name}.") for path in tmp_path.iterdir())
            mutate_source(source, mutation, image.source_version)
            changed = True

    if when == "before":
        mutate_source(source, mutation, image.source_version)
    with pytest.raises(ValueError, match="changed|truncated"):
        exporter(
            image, destination, overwrite=True, progress=change_once if when == "during" else None
        )
    assert destination.read_bytes() == b"previous output must survive"
    assert {path.name for path in tmp_path.iterdir()} == {source.name, destination.name}
    if when == "during":
        assert changed


@pytest.mark.parametrize("exporter", [export_binary, export_hex])
def test_modified_valid_hex_cache_is_rejected_without_creating_output(tmp_path, exporter):
    source, image = export_source(tmp_path, "hex")
    original_size = source.stat().st_size
    replacement = IntelHex()
    replacement.frombytes(b"WXYZ", offset=0x100)
    replacement.write_hex_file(str(source))
    assert source.stat().st_size == original_size
    os.utime(source, ns=(image.source_version[1] + 1_000_000_000,) * 2)
    assert image.segments[0].data == b"ABCD"
    destination = tmp_path / "must-not-exist.output"
    with pytest.raises(ValueError, match="changed since parsing.*same file size"):
        exporter(image, destination)
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize("exporter", [export_binary, export_hex])
def test_removed_source_cannot_replace_previous_output(tmp_path, exporter):
    source, image = export_source(tmp_path, "bin")
    source.unlink()
    destination = tmp_path / "previous.output"
    destination.write_bytes(b"previous")
    with pytest.raises(FileNotFoundError):
        exporter(image, destination, overwrite=True)
    assert destination.read_bytes() == b"previous"
