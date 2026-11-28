"""Validated BIN/Intel HEX/ELF metadata and bounded sparse-image conversion.

ELF binary exports use PT_LOAD file bytes; memory-only tails are never exported.
Physical and virtual addresses are explicitly selectable and never inferred for BIN.
"""

import hashlib
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

from elftools.elf.elffile import ELFFile
from intelhex import IntelHex

from embedded_toolkit.core.files import CancelledError, atomic_output

CHUNK = 1024 * 1024
MAX_IMAGE = 256 * CHUNK
Progress = Callable[[int], None] | None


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

    @classmethod
    def open(
        cls,
        path: str | Path,
        base_address: int | None = None,
        *,
        cancel: Event | None = None,
        max_symbols: int = 100_000,
    ) -> "FirmwareImage":
        path = Path(path)
        size = path.stat().st_size
        checkpoint(cancel)
        with path.open("rb") as stream:
            signature = stream.read(4)
            stream.seek(0)
            if signature == b"\x7fELF":
                elf = ELFFile(stream)
                if elf.num_sections() > 10_000 or elf.num_segments() > 65_536:
                    raise ValueError("ELF header count exceeds safety limits")
                segments = []
                programs = []
                for segment in elf.iter_segments():
                    header = dict(segment.header)
                    programs.append(header)
                    if header["p_type"] == "PT_LOAD":
                        offset, length = header["p_offset"], header["p_filesz"]
                        if offset < 0 or length > size - offset or length > header["p_memsz"]:
                            raise ValueError(f"ELF PT_LOAD file range invalid: offset {offset:#x}")
                        if any(
                            header[key] < 0 or header[key] + header["p_memsz"] > 1 << 64
                            for key in ("p_paddr", "p_vaddr")
                        ):
                            raise ValueError("ELF load segment address overflows 64 bits")
                        segments.append(
                            Segment(
                                header["p_paddr"],
                                header["p_vaddr"],
                                offset,
                                length,
                                header["p_memsz"],
                            )
                        )
                sections, symbols = [], []
                for section in elf.iter_sections():
                    checkpoint(cancel)
                    header = dict(section.header)
                    nobits = header["sh_type"] == "SHT_NOBITS"
                    length = 0 if nobits else header["sh_size"]
                    if length and (
                        header["sh_offset"] > size or length > size - header["sh_offset"]
                    ):
                        raise ValueError(f"ELF section {section.name} exceeds file bounds")
                    sections.append(
                        {
                            "name": section.name,
                            **header,
                            "file_size": length,
                            "section_size": header["sh_size"],
                            "memory_size": header["sh_size"] if header["sh_flags"] & 2 else 0,
                        }
                    )
                    if header["sh_type"] in ("SHT_SYMTAB", "SHT_DYNSYM"):
                        for symbol in section.iter_symbols():
                            if len(symbols) >= max_symbols:
                                raise ValueError(
                                    f"ELF symbol count exceeds safety limit {max_symbols}"
                                )
                            symbols.append({"name": symbol.name, **dict(symbol.entry)})
                metadata = {
                    "class": elf.elfclass,
                    "endianness": "little" if elf.little_endian else "big",
                    "architecture": elf.get_machine_arch(),
                    "entry": elf["e_entry"],
                    "header": dict(elf.header),
                    "program_headers": programs,
                }
                return cls(path, f"ELF{elf.elfclass}", segments, metadata, sections, symbols)
        if path.suffix.lower() in (".elf", ".axf", ".out"):
            raise ValueError("Invalid ELF magic at file offset 0")
        if path.suffix.lower() in (".hex", ".ihex") or signature.startswith(b":"):
            if size > MAX_IMAGE:
                raise ValueError("HEX source exceeds 256 MiB parser safety limit")
            image = IntelHex(str(path))
            segments = []
            total = 0
            for start, end in image.segments():
                checkpoint(cancel)
                total += end - start
                if total > MAX_IMAGE:
                    raise ValueError("HEX populated data exceeds parser safety limit")
                segments.append(
                    Segment(
                        start,
                        start,
                        0,
                        end - start,
                        end - start,
                        bytes(image.tobinarray(start=start, end=end - 1)),
                    )
                )
            return cls(path, "HEX", segments, {"start_address": image.start_addr})
        if base_address is not None and not 0 <= base_address < 1 << 64:
            raise ValueError("BIN load address must be an unsigned 64-bit integer")
        if base_address is not None and size > (1 << 64) - base_address:
            raise ValueError("BIN address range overflows 64 bits")
        return cls(
            path,
            "BIN",
            [Segment(base_address or 0, base_address or 0, 0, size, size)],
            {"base_address": base_address, "address_known": base_address is not None},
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


def file_hashes(
    path: str | Path, *, progress: Progress = None, cancel: Event | None = None
) -> dict[str, str]:
    path = Path(path)
    size = path.stat().st_size
    digests = {name: hashlib.new(name) for name in ("md5", "sha1", "sha256")}
    crc, position = 0, 0
    with path.open("rb") as stream:
        while block := stream.read(CHUNK):
            checkpoint(cancel)
            for digest in digests.values():
                digest.update(block)
            crc = zlib.crc32(block, crc)
            position += len(block)
            if progress:
                progress(int(position * 100 / max(size, 1)))
    checkpoint(cancel)
    return {**{name: digest.hexdigest() for name, digest in digests.items()}, "crc32": f"{crc:08X}"}


def analyze_firmware(
    path: str | Path,
    base_address: int | None = None,
    *,
    progress: Progress = None,
    cancel: Event | None = None,
) -> dict:
    image = FirmwareImage.open(path, base_address, cancel=cancel)
    stat = image.path.stat()
    return {
        "name": image.path.name,
        "size": stat.st_size,
        "modified_utc": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
        "format": image.format,
        "hashes": file_hashes(path, progress=progress, cancel=cancel),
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


def _hex_record(address: int, kind: int, data: bytes) -> bytes:
    body = bytes([len(data)]) + address.to_bytes(2, "big") + bytes([kind]) + data
    return b":" + (body + bytes([-sum(body) & 255])).hex().upper().encode("ascii") + b"\n"
