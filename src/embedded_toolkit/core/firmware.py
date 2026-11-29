"""Validated BIN/Intel HEX/ELF metadata and bounded sparse-image conversion.

ELF binary exports use PT_LOAD file bytes; memory-only tails are never exported.
Physical and virtual addresses are explicitly selectable and never inferred for BIN.
"""

import binascii
import hashlib
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import BinaryIO

from elftools.elf.elffile import ELFFile

from embedded_toolkit.core.files import CancelledError, atomic_output

CHUNK = 1024 * 1024
MAX_IMAGE = 256 * CHUNK
Progress = Callable[[int], None] | None


@dataclass(frozen=True)
class ParserLimits:
    """Explicit resource budgets; GUI uses these conservative defaults.

    Changing these is an explicit trusted-caller decision, never input-file data.
    BIN paging/export has separate streaming and output-span limits.
    """

    hex_source_bytes: int = 32 * CHUNK
    hex_data_bytes: int = 8 * CHUNK
    hex_records: int = 1_000_000
    hex_chunks: int = 65_536
    elf_sections: int = 4096
    elf_segments: int = 4096
    elf_table_bytes: int = 16 * CHUNK
    elf_decompressed_section_bytes: int = 16 * CHUNK
    elf_total_decompressed_bytes: int = 32 * CHUNK
    elf_symbols: int = 100_000
    elf_name_bytes: int = 4096
    elf_total_name_bytes: int = 8 * CHUNK

    def __post_init__(self) -> None:
        for name, value in self.__dict__.items():
            if type(value) is not int or value < 0:
                raise ValueError(f"ParserLimits.{name} must be a nonnegative integer")


def checkpoint(cancel: Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError("Operation cancelled")


@dataclass(frozen=True)
class Segment:
    physical: int
    virtual: int
    offset: int
    file_size: int
    memory_size: int
    data: bytes | None = field(default=None, repr=False)


@dataclass
class FirmwareImage:
    path: Path
    format: str
    segments: list[Segment]
    metadata: dict
    sections: list[dict] = field(default_factory=list)
    symbols: list[dict] = field(default_factory=list)
    source_version: tuple[int, int] | None = None

    @classmethod
    def open(
        cls,
        path: str | Path,
        base_address: int | None = None,
        *,
        cancel: Event | None = None,
        max_symbols: int | None = None,
        limits: ParserLimits | None = None,
    ) -> "FirmwareImage":
        limits = limits or ParserLimits()
        symbol_limit = limits.elf_symbols if max_symbols is None else max_symbols
        if type(symbol_limit) is not int or symbol_limit < 0:
            raise ValueError("max_symbols must be a nonnegative integer")
        path = Path(path)
        source_stat = path.stat()
        size = source_stat.st_size
        checkpoint(cancel)
        with path.open("rb") as stream:
            signature = stream.read(4)
            stream.seek(0)
            if signature == b"\x7fELF":
                image = _load_elf(path, stream, size, limits, symbol_limit, cancel)
                _unchanged(path, source_stat)
                image.source_version = (source_stat.st_size, source_stat.st_mtime_ns)
                return image
        if path.suffix.lower() in (".elf", ".axf", ".out"):
            raise ValueError("Invalid ELF magic at file offset 0")
        if path.suffix.lower() in (".hex", ".ihex") or signature.startswith(b":"):
            image = _load_hex(path, size, limits, cancel)
            _unchanged(path, source_stat)
            image.source_version = (source_stat.st_size, source_stat.st_mtime_ns)
            return image
        if base_address is not None and not 0 <= base_address < 1 << 64:
            raise ValueError("BIN load address must be an unsigned 64-bit integer")
        if base_address is not None and size > (1 << 64) - base_address:
            raise ValueError("BIN address range overflows 64 bits")
        return cls(
            path,
            "BIN",
            [Segment(base_address or 0, base_address or 0, 0, size, size)],
            {"base_address": base_address, "address_known": base_address is not None},
            source_version=(source_stat.st_size, source_stat.st_mtime_ns),
        )

    def address_range(self, address_type: str = "physical") -> tuple[int, int] | None:
        if address_type not in ("physical", "virtual"):
            raise ValueError("Address type must be physical or virtual")
        if self.format == "BIN" and not self.metadata["address_known"]:
            return None
        populated = [segment for segment in self.segments if segment.file_size]
        if not populated:
            return None
        return (
            min(getattr(s, address_type) for s in populated),
            max(getattr(s, address_type) + s.file_size for s in populated),
        )


def _source_change_reason(original: tuple[int, int], current: tuple[int, int]) -> str:
    if current[0] < original[0]:
        return f"truncated from {original[0]} to {current[0]} bytes"
    if current[0] > original[0]:
        return f"size increased from {original[0]} to {current[0]} bytes"
    return "modification time changed (same file size)"


def _unchanged(path: Path, original, *, operation: str = "parsing") -> None:
    current = path.stat()
    expected_version = (original.st_size, original.st_mtime_ns)
    current_version = (current.st_size, current.st_mtime_ns)
    if current_version != expected_version:
        reason = _source_change_reason(expected_version, current_version)
        raise ValueError(f"Firmware source changed during {operation}: {reason}; reopen the file")


def _image_source_stat(image: FirmwareImage):
    """Use the parse-time source version for cached HEX and file-backed formats alike."""
    stat = image.path.stat()
    current_version = (stat.st_size, stat.st_mtime_ns)
    if image.source_version is not None and current_version != image.source_version:
        reason = _source_change_reason(image.source_version, current_version)
        raise ValueError(f"Firmware source changed since parsing: {reason}; reopen the file")
    return stat


def _budget(name: str, actual: int, maximum: int, context: str) -> None:
    if actual > maximum:
        raise ValueError(
            f"{context}: {name} {actual:,} exceeds limit {maximum:,}; "
            f"use an explicit trusted ParserLimits override or a smaller file"
        )


def _load_hex(path: Path, size: int, limits: ParserLimits, cancel: Event | None) -> FirmwareImage:
    """Stream records into contiguous chunks, never a dictionary entry per byte."""
    _budget("hex_source_bytes", size, limits.hex_source_bytes, "HEX source")
    chunks: list[tuple[int, bytearray, int, int]] = []
    base, total, records, line_number = 0, 0, 0, 0
    start_address, eof = None, False
    with path.open("rb") as stream:
        while True:
            checkpoint(cancel)
            offset = stream.tell()
            raw_line = stream.readline(1025)
            if not raw_line:
                break
            line_number += 1
            context = f"HEX line {line_number}, file offset {offset:#x}"
            _budget("hex_source_bytes", stream.tell(), limits.hex_source_bytes, context)
            if len(raw_line) > 1024:
                raise ValueError(f"{context}: record line exceeds 1024 bytes")
            line = raw_line.strip()
            if not line:
                continue
            if eof:
                raise ValueError(f"{context}: data after EOF record")
            records += 1
            _budget("hex_records", records, limits.hex_records, context)
            if not line.startswith(b":"):
                raise ValueError(f"{context}: expected ':' record marker")
            try:
                record = binascii.unhexlify(line[1:])
            except binascii.Error as exc:
                raise ValueError(f"{context}: invalid hexadecimal record: {exc}") from exc
            if len(record) < 5 or len(record) != record[0] + 5:
                raise ValueError(f"{context}: invalid record byte count")
            if sum(record) & 255:
                raise ValueError(f"{context}: checksum mismatch")
            address, kind = int.from_bytes(record[1:3], "big"), record[3]
            payload = record[4:-1]
            if kind == 0:
                absolute = base + address
                if absolute + len(payload) > 1 << 32:
                    raise ValueError(f"{context}: data address exceeds 32-bit Intel HEX range")
                total += len(payload)
                _budget("hex_data_bytes", total, limits.hex_data_bytes, context)
                if payload:
                    if (
                        chunks
                        and chunks[-1][0] + len(chunks[-1][1]) == absolute
                        and len(chunks[-1][1]) + len(payload) <= CHUNK
                    ):
                        chunks[-1][1].extend(payload)
                    else:
                        _budget("hex_chunks", len(chunks) + 1, limits.hex_chunks, context)
                        chunks.append((absolute, bytearray(payload), line_number, offset))
            else:
                expected = {1: 0, 2: 2, 3: 4, 4: 2, 5: 4}.get(kind)
                if expected is None or len(payload) != expected or address != 0:
                    raise ValueError(f"{context}: invalid record type/length/address (type {kind})")
                if kind == 1:
                    eof = True
                elif kind in (2, 4):
                    base = int.from_bytes(payload, "big") << (4 if kind == 2 else 16)
                else:
                    if start_address is not None:
                        raise ValueError(f"{context}: duplicate start-address record")
                    start_address = (
                        {
                            "CS": int.from_bytes(payload[:2], "big"),
                            "IP": int.from_bytes(payload[2:], "big"),
                        }
                        if kind == 3
                        else {"EIP": int.from_bytes(payload, "big")}
                    )
    if not eof:
        raise ValueError(f"HEX file offset {size:#x}: missing EOF record")
    chunks.sort(key=lambda chunk: chunk[0])
    previous_end = 0
    segments = []
    for address, data, line_number, offset in chunks:
        checkpoint(cancel)
        if address < previous_end:
            raise ValueError(
                f"HEX line {line_number}, file offset {offset:#x}: "
                f"overlapping/duplicate data address {address:#x}"
            )
        segments.append(Segment(address, address, 0, len(data), len(data), bytes(data)))
        previous_end = address + len(data)
    return FirmwareImage(path, "HEX", segments, {"start_address": start_address})


def _read_at(
    stream: BinaryIO, offset: int, length: int, cancel: Event | None, context: str
) -> bytes:
    checkpoint(cancel)
    stream.seek(offset)
    data = stream.read(length)
    if len(data) != length:
        raise ValueError(f"{context}: truncated data at file offset {offset:#x}")
    return data


def _load_elf(
    path: Path,
    stream: BinaryIO,
    size: int,
    limits: ParserLimits,
    symbol_limit: int,
    cancel: Event | None,
) -> FirmwareImage:
    elf = ELFFile(stream)
    section_count, program_count = elf.num_sections(), elf.num_segments()
    _budget("elf_sections", section_count, limits.elf_sections, "ELF header at offset 0x0")
    _budget("elf_segments", program_count, limits.elf_segments, "ELF header at offset 0x0")

    def headers(count, offset, entry_size, structure, kind):
        if not count:
            return []
        if entry_size != structure.sizeof() or offset > size or count * entry_size > size - offset:
            raise ValueError(f"ELF {kind} header table invalid at file offset {offset:#x}")
        return [
            dict(
                structure.parse(
                    _read_at(
                        stream,
                        offset + index * entry_size,
                        entry_size,
                        cancel,
                        f"ELF {kind} #{index}",
                    )
                )
            )
            for index in range(count)
        ]

    section_headers = headers(
        section_count, elf["e_shoff"], elf["e_shentsize"], elf.structs.Elf_Shdr, "section"
    )
    programs = headers(
        program_count, elf["e_phoff"], elf["e_phentsize"], elf.structs.Elf_Phdr, "program"
    )
    name_index = elf.get_shstrndx() if section_count else 0
    if not isinstance(name_index, int) or not 0 <= name_index < max(section_count, 1):
        raise ValueError("ELF section-name string-table index is out of range at header offset 0x0")
    raw_names = b""
    if name_index:
        header = section_headers[name_index]
        if (
            header["sh_type"] == "SHT_STRTAB"
            and not header["sh_flags"] & 0x800
            and header["sh_size"] <= limits.elf_table_bytes
            and header["sh_offset"] <= size
            and header["sh_size"] <= size - header["sh_offset"]
        ):
            raw_names = _read_at(
                stream,
                header["sh_offset"],
                header["sh_size"],
                cancel,
                "ELF section-name string table",
            )

    def context(index):
        header = section_headers[index]
        start = header["sh_name"]
        end = raw_names.find(b"\0", start, start + limits.elf_name_bytes + 1)
        name = raw_names[start:end].decode("utf-8", "replace") if end >= 0 else f"#{index}"
        return f"ELF section {name!r} (#{index}) at file offset {header['sh_offset']:#x}"

    logical_sizes, compression = [], {}
    table_bytes, decompressed_bytes, symbol_count = 0, 0, 0
    for index, header in enumerate(section_headers):
        checkpoint(cancel)
        label = context(index)
        length = 0 if header["sh_type"] in ("SHT_NULL", "SHT_NOBITS") else header["sh_size"]
        if length and (header["sh_offset"] > size or length > size - header["sh_offset"]):
            raise ValueError(f"{label}: section exceeds file bounds")
        if header["sh_flags"] & 2 and header["sh_addr"] + header["sh_size"] > 1 << elf.elfclass:
            raise ValueError(f"{label}: runtime address overflows ELF{elf.elfclass}")
        logical_size = header["sh_size"]
        if header["sh_flags"] & 0x800:
            compression_size = elf.structs.Elf_Chdr.sizeof()
            if length < compression_size or header["sh_flags"] & 2:
                raise ValueError(f"{label}: invalid compressed section header/ALLOC flags")
            compressed_header = elf.structs.Elf_Chdr.parse(
                _read_at(stream, header["sh_offset"], compression_size, cancel, label)
            )
            if compressed_header["ch_type"] != "ELFCOMPRESS_ZLIB":
                raise ValueError(
                    f"{label}: unsupported ELF compression type {compressed_header['ch_type']}"
                )
            logical_size = compressed_header["ch_size"]
            _budget(
                "elf_decompressed_section_bytes",
                logical_size,
                limits.elf_decompressed_section_bytes,
                label,
            )
            decompressed_bytes += logical_size
            _budget(
                "elf_total_decompressed_bytes",
                decompressed_bytes,
                limits.elf_total_decompressed_bytes,
                label,
            )
            compression[index] = compression_size
        logical_sizes.append(logical_size)
        if header["sh_type"] in ("SHT_STRTAB", "SHT_SYMTAB", "SHT_DYNSYM"):
            table_bytes += max(length, logical_size)
            _budget("elf_table_bytes", table_bytes, limits.elf_table_bytes, label)
        if header["sh_type"] in ("SHT_SYMTAB", "SHT_DYNSYM"):
            entry_size = elf.structs.Elf_Sym.sizeof()
            if header["sh_entsize"] != entry_size or logical_size % entry_size:
                raise ValueError(f"{label}: invalid symbol entry size/table length")
            symbol_count += logical_size // entry_size
            _budget("symbol count", symbol_count, symbol_limit, label)
            link = header["sh_link"]
            if link >= section_count or section_headers[link]["sh_type"] != "SHT_STRTAB":
                raise ValueError(f"{label}: symbol string-table link {link} is invalid")
    if name_index and section_headers[name_index]["sh_type"] != "SHT_STRTAB":
        raise ValueError(f"{context(name_index)}: section-name table is not SHT_STRTAB")
    cached_tables = {name_index: raw_names} if raw_names else {}

    def table_data(index):
        if index in cached_tables:
            return cached_tables[index]
        header = section_headers[index]
        data = _read_at(stream, header["sh_offset"], header["sh_size"], cancel, context(index))
        if index in compression:
            decoder = zlib.decompressobj()
            try:
                data = decoder.decompress(data[compression[index] :], logical_sizes[index] + 1)
            except zlib.error as exc:
                raise ValueError(f"{context(index)}: corrupt zlib data: {exc}") from exc
            if (
                len(data) != logical_sizes[index]
                or not decoder.eof
                or decoder.unused_data
                or decoder.unconsumed_tail
            ):
                raise ValueError(f"{context(index)}: decompressed length/stream mismatch")
        cached_tables[index] = data
        return data

    name_bytes = 0

    def string(data, offset, label):
        nonlocal name_bytes
        if offset == 0 and not data:
            return ""
        if not 0 <= offset < len(data):
            raise ValueError(f"{label}: string offset {offset:#x} is outside its string table")
        end = data.find(b"\0", offset, offset + limits.elf_name_bytes + 1)
        if end < 0:
            raise ValueError(
                f"{label}: unterminated name or elf_name_bytes limit exceeded "
                f"at string offset {offset:#x}"
            )
        name_bytes += end - offset
        _budget("elf_total_name_bytes", name_bytes, limits.elf_total_name_bytes, label)
        return data[offset:end].decode("utf-8", "replace")

    names = table_data(name_index) if name_index else b""
    raw_names = names
    sections, symbols, segments = [], [], []
    for index, header in enumerate(section_headers):
        checkpoint(cancel)
        name = string(names, header["sh_name"], context(index))
        nobits = header["sh_type"] in ("SHT_NULL", "SHT_NOBITS")
        sections.append(
            {
                "name": name,
                **header,
                "file_size": 0 if nobits else header["sh_size"],
                "section_size": logical_sizes[index],
                "memory_size": header["sh_size"] if header["sh_flags"] & 2 else 0,
            }
        )
        if header["sh_type"] in ("SHT_SYMTAB", "SHT_DYNSYM"):
            data, strings = table_data(index), table_data(header["sh_link"])
            entry_size = elf.structs.Elf_Sym.sizeof()
            for position in range(0, len(data), entry_size):
                checkpoint(cancel)
                entry = dict(elf.structs.Elf_Sym.parse(data[position : position + entry_size]))
                name = string(
                    strings, entry["st_name"], f"{context(index)}, symbol {position // entry_size}"
                )
                symbols.append({"name": name, **entry})
    for header in programs:
        checkpoint(cancel)
        offset, length = header["p_offset"], header["p_filesz"]
        label = f"ELF {header['p_type']} at file offset {offset:#x}"
        if length and (offset > size or length > size - offset):
            raise ValueError(f"{label}: file range invalid")
        if header["p_type"] == "PT_LOAD":
            if length > header["p_memsz"]:
                raise ValueError(f"{label}: file bytes exceed runtime memory size")
            if any(
                header[key] + header["p_memsz"] > 1 << elf.elfclass
                for key in ("p_paddr", "p_vaddr")
            ):
                raise ValueError(f"{label}: load segment address overflows ELF{elf.elfclass}")
            segments.append(
                Segment(header["p_paddr"], header["p_vaddr"], offset, length, header["p_memsz"])
            )
    metadata = {
        "class": elf.elfclass,
        "endianness": "little" if elf.little_endian else "big",
        "architecture": elf.get_machine_arch(),
        "entry": elf["e_entry"],
        "header": dict(elf.header),
        "program_headers": programs,
    }
    return FirmwareImage(path, f"ELF{elf.elfclass}", segments, metadata, sections, symbols)


def file_hashes(
    path: str | Path, *, progress: Progress = None, cancel: Event | None = None
) -> dict[str, str]:
    path = Path(path)
    source_stat = path.stat()
    size = source_stat.st_size
    digests = {name: hashlib.new(name) for name in ("md5", "sha1", "sha256")}
    crc, position = 0, 0
    with path.open("rb") as stream:
        while position < size:
            checkpoint(cancel)
            block = stream.read(min(CHUNK, size - position))
            if not block:
                raise ValueError(f"Firmware truncated while hashing at file offset {position:#x}")
            for digest in digests.values():
                digest.update(block)
            crc = zlib.crc32(block, crc)
            position += len(block)
            if progress:
                progress(int(position * 100 / max(size, 1)))
    checkpoint(cancel)
    _unchanged(path, source_stat)
    return {**{name: digest.hexdigest() for name, digest in digests.items()}, "crc32": f"{crc:08X}"}


def analyze_firmware(
    path: str | Path,
    base_address: int | None = None,
    *,
    progress: Progress = None,
    cancel: Event | None = None,
) -> dict:
    image = FirmwareImage.open(path, base_address, cancel=cancel)
    return analyze_image(image, progress=progress, cancel=cancel)


def analyze_image(
    image: FirmwareImage, *, progress: Progress = None, cancel: Event | None = None
) -> dict:
    """Hash an already parsed image and reuse its bounded metadata, without reparsing."""
    checkpoint(cancel)
    stat = _image_source_stat(image)
    return {
        "name": image.path.name,
        "size": stat.st_size,
        "modified_utc": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
        "format": image.format,
        "hashes": file_hashes(image.path, progress=progress, cancel=cancel),
        "physical_range": image.address_range("physical"),
        "virtual_range": image.address_range("virtual"),
        "metadata": image.metadata,
        "sections": image.sections,
        "symbols": image.symbols,
        "segments": [
            {
                "physical": s.physical,
                "virtual": s.virtual,
                "offset": s.offset,
                "file_size": s.file_size,
                "memory_size": s.memory_size,
            }
            for s in image.segments
        ],
    }


def export_plan(
    image: FirmwareImage,
    start: int | None = None,
    end: int | None = None,
    *,
    address_type: str = "physical",
    fill: int = 255,
    max_size: int = MAX_IMAGE,
) -> dict:
    limits = image.address_range(address_type)
    if limits is None:
        raise ValueError("No known load address; specify a BIN base address or use populated data")
    start = limits[0] if start is None else start
    end = limits[1] if end is None else end
    if start < 0 or end <= start or end > 1 << 64:
        raise ValueError("Invalid half-open output address range")
    if end - start > max_size:
        raise ValueError(f"Output span {end - start} exceeds limit {max_size} bytes")
    if not 0 <= fill <= 255:
        raise ValueError("Fill byte must be 0..255")
    previous = None
    for segment in sorted(image.segments, key=lambda s: getattr(s, address_type)):
        address = getattr(segment, address_type)
        if not segment.file_size:
            continue
        if previous is not None and address < previous:
            raise ValueError(f"Overlapping load segments at {address:#x}")
        previous = address + segment.file_size
    return {
        "start": start,
        "end": end,
        "size": end - start,
        "fill": fill,
        "address_type": address_type,
        "memory_only_tails": "excluded",
    }


def export_binary(
    image: FirmwareImage,
    destination: str | Path,
    start: int | None = None,
    end: int | None = None,
    *,
    fill: int = 255,
    address_type: str = "physical",
    max_size: int = MAX_IMAGE,
    overwrite: bool = False,
    progress: Progress = None,
    cancel: Event | None = None,
) -> dict:
    source_stat = _image_source_stat(image)
    plan = export_plan(image, start, end, address_type=address_type, fill=fill, max_size=max_size)
    if image.path.resolve() == Path(destination).resolve():
        raise ValueError("Firmware conversion cannot overwrite its source")
    with image.path.open("rb") as source, atomic_output(destination, overwrite=overwrite) as output:
        remaining = plan["size"]
        while remaining:
            checkpoint(cancel)
            block = bytes([fill]) * min(CHUNK, remaining)
            output.write(block)
            remaining -= len(block)
            if progress:
                progress(int(50 * (plan["size"] - remaining) / plan["size"]))
        for segment in image.segments:
            address = getattr(segment, address_type)
            left, right = max(address, plan["start"]), min(address + segment.file_size, plan["end"])
            if left >= right:
                continue
            output.seek(left - plan["start"])
            offset, remaining = left - address, right - left
            source.seek(segment.offset + offset)
            while remaining:
                checkpoint(cancel)
                amount = min(CHUNK, remaining)
                block = (
                    segment.data[offset : offset + amount]
                    if segment.data is not None
                    else source.read(amount)
                )
                if len(block) != amount:
                    raise ValueError(f"Source changed/truncated at file offset {source.tell():#x}")
                output.write(block)
                offset += amount
                remaining -= amount
        checkpoint(cancel)
        _unchanged(image.path, source_stat, operation="BIN export")
    if progress:
        progress(100)
    return plan


def export_hex(
    image: FirmwareImage,
    destination: str | Path,
    *,
    start: int | None = None,
    end: int | None = None,
    address_type: str = "physical",
    overwrite: bool = False,
    progress: Progress = None,
    cancel: Event | None = None,
) -> None:
    source_stat = _image_source_stat(image)
    plan = export_plan(image, start, end, address_type=address_type)
    if image.path.resolve() == Path(destination).resolve():
        raise ValueError("Firmware conversion cannot overwrite its source")
    # Write each record directly; no address-span-sized in-memory array is created.
    with image.path.open("rb") as source, atomic_output(destination, overwrite=overwrite) as output:
        upper = None
        total = sum(segment.file_size for segment in image.segments)
        done = 0
        for segment in sorted(image.segments, key=lambda s: getattr(s, address_type)):
            address = getattr(segment, address_type)
            left = max(address, plan["start"])
            right = min(address + segment.file_size, plan["end"])
            if left >= right:
                continue
            if right > 1 << 32:
                raise ValueError("Intel HEX supports at most 32-bit linear addresses")
            source.seek(segment.offset + left - address)
            position = left - address
            while position < right - address:
                checkpoint(cancel)
                current = address + position
                if upper != current >> 16:
                    upper = current >> 16
                    output.write(_hex_record(0, 4, upper.to_bytes(2, "big")))
                length = min(16, right - address - position, 0x10000 - (current & 0xFFFF))
                block = (
                    segment.data[position : position + length]
                    if segment.data is not None
                    else source.read(length)
                )
                if len(block) != length:
                    raise ValueError("Source changed/truncated during HEX export")
                output.write(_hex_record(current & 0xFFFF, 0, block))
                position += length
                done += length
                if progress:
                    progress(int(done * 100 / max(total, 1)))
        output.write(_hex_record(0, 1, b""))
        checkpoint(cancel)
        _unchanged(image.path, source_stat, operation="HEX export")


def _hex_record(address: int, kind: int, data: bytes) -> bytes:
    body = bytes([len(data)]) + address.to_bytes(2, "big") + bytes([kind]) + data
    return b":" + (body + bytes([-sum(body) & 255])).hex().upper().encode("ascii") + b"\n"
