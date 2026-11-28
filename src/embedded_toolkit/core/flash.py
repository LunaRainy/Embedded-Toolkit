"""Validated Flash layout serialization and transactional, verified image generation."""

import hashlib
import json
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event

from embedded_toolkit.core.files import atomic_output
from embedded_toolkit.core.firmware import CHUNK, MAX_IMAGE, Progress, checkpoint


@dataclass
class Partition:
    name: str
    start: int
    size: int
    alignment: int = 1
    description: str = ""
    firmware: str = ""
    fill: int = 255

    @property
    def end(self) -> int:
        return self.start + self.size


@dataclass
class FlashLayout:
    base: int
    size: int
    alignment: int = 1
    partitions: list[Partition] = field(default_factory=list)
    version: int = 1

    def validate(self) -> list[tuple[int, int]]:
        if self.version != 1:
            raise ValueError(f"Unsupported Flash configuration version: {self.version}")
        if self.base < 0 or self.size <= 0 or self.base + self.size > 1 << 64:
            raise ValueError("Flash address range is invalid or overflows 64 bits")
        if self.alignment <= 0 or self.base % self.alignment or self.size % self.alignment:
            raise ValueError("Flash base/size must satisfy positive alignment")
        names = set()
        previous = self.base
        unallocated = []
        for part in sorted(self.partitions, key=lambda p: p.start):
            if not part.name.strip() or part.name in names:
                raise ValueError(f"Empty or duplicate partition name: {part.name!r}")
            names.add(part.name)
            if part.start < self.base or part.size <= 0 or part.end > self.base + self.size:
                raise ValueError(f"Partition {part.name}: address range is outside Flash")
            if part.start < previous:
                raise ValueError(f"Partition {part.name}: overlap at {part.start:#x}")
            if (
                part.alignment <= 0
                or part.start % part.alignment
                or part.size % part.alignment
                or part.start % self.alignment
                or part.size % self.alignment
            ):
                raise ValueError(f"Partition {part.name}: start/size alignment error")
            if not 0 <= part.fill <= 255:
                raise ValueError(f"Partition {part.name}: fill byte must be 0..255")
            if part.firmware:
                file_size = Path(part.firmware).stat().st_size
                if file_size > part.size:
                    raise ValueError(
                        f"Partition {part.name}: firmware {file_size} exceeds {part.size}"
                    )
            if previous < part.start:
                unallocated.append((previous, part.start))
            previous = part.end
        if previous < self.base + self.size:
            unallocated.append((previous, self.base + self.size))
        return unallocated

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "FlashLayout":
        if len(text) > 4 * CHUNK:
            raise ValueError("Flash configuration exceeds 4 MiB")
        value = json.loads(text)
        if not isinstance(value, dict) or not isinstance(value.get("partitions"), list):
            raise ValueError("Flash configuration must contain a partitions array")
        if len(value["partitions"]) > 4096:
            raise ValueError("Flash configuration exceeds 4096 partitions")
        partitions = [Partition(**part) for part in value.pop("partitions")]
        layout = cls(**value, partitions=partitions)
        layout.validate()
        return layout

    @classmethod
    def example(
        cls,
        kind: int = 0,
        *,
        base: int = 0x08000000,
        size: int = 1024 * 1024,
        alignment: int = 4096,
    ) -> "FlashLayout":
        names = (
            ("Bootloader", "APP"),
            ("Bootloader", "APP", "Data"),
            ("Bootloader", "APP A", "APP B"),
            ("Bootloader", "BCB", "APP A", "APP B", "Config"),
        )
        if not 0 <= kind < len(names) or alignment <= 0:
            raise ValueError("Unknown layout example or invalid alignment")
        unit = size // len(names[kind]) // alignment * alignment
        if unit <= 0:
            raise ValueError("Flash is too small for example partitions")
        partitions = [
            Partition(
                name, base + index * unit, unit, alignment, "Example only; verify chip memory map"
            )
            for index, name in enumerate(names[kind])
        ]
        partitions[-1].size = size - unit * (len(partitions) - 1)
        layout = cls(base, size, alignment, partitions)
        layout.validate()
        return layout


def merge_image(
    layout: FlashLayout,
    destination: str | Path,
    *,
    fill: int = 255,
    max_size: int = MAX_IMAGE,
    overwrite: bool = False,
    progress: Progress = None,
    cancel: Event | None = None,
) -> dict:
    unallocated = layout.validate()
    if layout.size > max_size:
        raise ValueError(f"Flash image size {layout.size} exceeds limit {max_size}")
    if not 0 <= fill <= 255:
        raise ValueError("Fill byte must be 0..255")
    if any(
        part.firmware and Path(part.firmware).resolve() == Path(destination).resolve()
        for part in layout.partitions
    ):
        raise ValueError("Output image cannot overwrite a source firmware")
    source_versions = {
        part.firmware: (Path(part.firmware).stat().st_size, Path(part.firmware).stat().st_mtime_ns)
        for part in layout.partitions
        if part.firmware
    }
    # Read back the actual temporary file before committing an output or reporting success.
    with atomic_output(destination, overwrite=overwrite) as output:
        remaining = layout.size
        while remaining:
            checkpoint(cancel)
            block = bytes([fill]) * min(CHUNK, remaining)
            output.write(block)
            remaining -= len(block)
            if progress:
                progress(int(40 * (layout.size - remaining) / layout.size))
        for part in layout.partitions:
            output.seek(part.start - layout.base)
            remaining = part.size
            while remaining:
                checkpoint(cancel)
                block = bytes([part.fill]) * min(CHUNK, remaining)
                output.write(block)
                remaining -= len(block)
            if part.firmware:
                output.seek(part.start - layout.base)
                with Path(part.firmware).open("rb") as source:
                    copied = 0
                    while block := source.read(CHUNK):
                        checkpoint(cancel)
                        copied += len(block)
                        if copied > part.size:
                            raise ValueError(f"Partition {part.name}: source grew beyond partition")
                        output.write(block)
        output.flush()
        for part in layout.partitions:
            if not part.firmware:
                continue
            output.seek(part.start - layout.base)
            with Path(part.firmware).open("rb") as source:
                while block := source.read(CHUNK):
                    checkpoint(cancel)
                    if output.read(len(block)) != block:
                        raise ValueError(f"Partition {part.name}: readback verification failed")
            current = Path(part.firmware).stat()
            if (current.st_size, current.st_mtime_ns) != source_versions[part.firmware]:
                raise ValueError(f"Partition {part.name}: source changed during generation")
        output.seek(0)
        digests = {name: hashlib.new(name) for name in ("md5", "sha1", "sha256")}
        crc, done = 0, 0
        while block := output.read(CHUNK):
            checkpoint(cancel)
            for digest in digests.values():
                digest.update(block)
            crc = zlib.crc32(block, crc)
            done += len(block)
            if progress:
                progress(40 + int(done * 60 / layout.size))
        hashes = {
            **{name: digest.hexdigest() for name, digest in digests.items()},
            "crc32": f"{crc:08X}",
        }
        checkpoint(cancel)
    return {
        "start": layout.base,
        "size": layout.size,
        "fill": fill,
        "hashes": hashes,
        "verified": True,
        "unallocated": unallocated,
        "partitions": [asdict(part) for part in layout.partitions],
    }
