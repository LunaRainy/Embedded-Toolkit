"""Bounded file helpers and transactional output writing."""

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO


class CancelledError(Exception):
    """Raised cooperatively before committing an output file."""


@contextmanager
def atomic_output(path: str | Path, *, overwrite: bool = False) -> Iterator[BinaryIO]:
    """Write to a sibling temporary file and commit only after successful completion."""
    destination = Path(path)
    if destination.exists() and not overwrite:
        raise FileExistsError(f"Output exists: {destination}")
    fd, name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w+b") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, destination)
        else:
            # Hard-link creation is atomic and cannot overwrite a concurrently created file.
            os.link(temporary, destination)
            temporary.unlink()
    finally:
        temporary.unlink(missing_ok=True)


def check_range(size: int, offset: int, length: int | None = None) -> tuple[int, int]:
    """Validate a half-open file range; an empty range at EOF is valid."""
    if length is None:
        length = size - offset
    if offset < 0 or length < 0 or offset > size or length > size - offset:
        raise ValueError(f"Range offset={offset}, length={length} exceeds file size {size}")
    return offset, length


def parse_hex(text: str) -> bytes:
    """Parse whitespace-separated hex bytes, retaining precise input errors."""
    try:
        return bytes.fromhex(text)
    except ValueError as exc:
        raise ValueError(f"Invalid HEX input: {exc}") from exc
