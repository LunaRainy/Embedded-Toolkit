"""Bounded incremental binary frame parsing with explicit wire-format rules."""

from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, fields, replace
from threading import Event

from embedded_toolkit.core.configuration import dump_config_json, load_config_json
from embedded_toolkit.core.files import CancelledError

MAX_CONFIG_BYTES = 1024 * 1024
MAX_FIELDS = 128
MAX_FIELD_BYTES = 1024
MAX_TOTAL_FIELD_BYTES = 16384
MAX_MARKER_BYTES = 4096
MAX_FEED_BYTES = 1024 * 1024
MAX_RESULT_FRAMES = 65536
MAX_RESULT_FIELDS = 16384
MAX_RESULT_TEXT_BYTES = 8 * 1024 * 1024
MAX_WORK_BYTES = 32 * 1024 * 1024


class ProtocolResourceError(ValueError):
    """A bounded parser operation could not safely materialize additional results."""


def _text(value: str, name: str, maximum: int, *, empty: bool = False) -> None:
    if type(value) is not str:
        raise ValueError(f"{name} must be a string")
    try:
        length = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError(f"{name} contains an unpaired Unicode surrogate") from exc
    if length > maximum or (not empty and not value.strip()):
        raise ValueError(f"{name} must contain {'0' if empty else '1'}–{maximum} UTF-8 bytes")


def _integer(value: int, name: str, minimum: int, maximum: int) -> None:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer (not bool) in {minimum}..{maximum}")


def modbus_crc(data: bytes, *, cancel: Event | None = None) -> int:
    value = 0xFFFF
    for index, byte in enumerate(data):
        if index % 4096 == 0 and cancel is not None and cancel.is_set():
            raise CancelledError("Protocol checksum cancelled")
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value


@dataclass(frozen=True)
class FrameField:
    name: str
    offset: int
    length: int
    byteorder: str = "little"
    signed: bool = False


@dataclass
class ProtocolConfig:
    name: str = "Custom test protocol"
    header: str = "AA55"
    trailer: str = ""
    mode: str = "length"
    fixed_length: int = 8
    length_offset: int = 2
    length_size: int = 1
    length_adjustment: int = 4
    byteorder: str = "little"
    checksum: str = "sum8"
    checksum_offset: int = -1
    checksum_start: int = 0
    checksum_end: int = -1
    checksum_byteorder: str = "little"
    max_length: int = 65536
    max_buffer: int = 131072
    fields: list[FrameField] = field(default_factory=lambda: [FrameField("payload_length", 2, 1)])

    def validate(self) -> None:
        _text(self.name, "name", 256)
        _text(self.header, "header", MAX_MARKER_BYTES * 3, empty=True)
        _text(self.trailer, "trailer", MAX_MARKER_BYTES * 3, empty=True)
        for name in ("mode", "byteorder", "checksum", "checksum_byteorder"):
            _text(getattr(self, name), name, 32)
        for name in (
            "fixed_length",
            "length_offset",
            "length_size",
            "length_adjustment",
            "checksum_offset",
            "checksum_start",
            "checksum_end",
        ):
            _integer(getattr(self, name), name, -16 * 1024 * 1024, 16 * 1024 * 1024)
        _integer(self.max_length, "max_length", 1, 16 * 1024 * 1024)
        _integer(self.max_buffer, "max_buffer", self.max_length, 32 * 1024 * 1024)
        try:
            header = bytes.fromhex(self.header)
            trailer = bytes.fromhex(self.trailer)
        except ValueError as exc:
            raise ValueError(f"Header/trailer HEX is invalid: {exc}") from exc
        if len(header) > MAX_MARKER_BYTES or len(trailer) > MAX_MARKER_BYTES:
            raise ValueError(
                f"Header/trailer markers must each be at most {MAX_MARKER_BYTES} bytes"
            )
        if self.mode not in ("fixed", "length", "delimiter"):
            raise ValueError("Frame mode must be fixed, length or delimiter")
        if self.byteorder not in ("little", "big") or self.checksum_byteorder not in (
            "little",
            "big",
        ):
            raise ValueError("Byte order must be little or big")
        if len(header) + len(trailer) > self.max_length:
            raise ValueError("Header and trailer exceed maximum frame length")
        if self.mode == "fixed" and not max(1, len(header)) <= self.fixed_length <= self.max_length:
            raise ValueError("Fixed frame length is outside valid limits")
        if self.mode == "length" and (
            self.length_offset < len(header)
            or self.length_size not in (1, 2, 4)
            or self.length_offset + self.length_size > self.max_length
        ):
            raise ValueError("Length field must follow the header and fit in the frame")
        if self.mode == "delimiter" and not trailer:
            raise ValueError("Delimited frames require a nonempty trailer")
        if self.checksum not in ("none", "sum8", "xor8", "modbus_crc16"):
            raise ValueError("Unsupported checksum; use none/sum8/xor8/modbus_crc16")
        if type(self.fields) is not list or len(self.fields) > MAX_FIELDS:
            raise ValueError(f"fields must be an array with at most {MAX_FIELDS} entries")
        names: set[str] = set()
        total_bytes = 0
        for index, item in enumerate(self.fields):
            if not isinstance(item, FrameField):
                raise ValueError(f"fields[{index}] must be a FrameField object")
            _text(item.name, f"fields[{index}].name", 128)
            if any(ord(char) < 32 or ord(char) == 127 for char in item.name):
                raise ValueError(f"fields[{index}].name contains control characters")
            _integer(item.offset, f"fields[{index}].offset", 0, self.max_length)
            _integer(item.length, f"fields[{index}].length", 1, MAX_FIELD_BYTES)
            if type(item.signed) is not bool:
                raise ValueError(f"fields[{index}].signed must be a boolean")
            _text(item.byteorder, f"fields[{index}].byteorder", 6)
            if not item.name or item.name in names:
                raise ValueError("Field names must be nonempty and unique")
            names.add(item.name)
            if item.offset < 0 or item.length <= 0 or item.offset + item.length > self.max_length:
                raise ValueError(f"Field {item.name}: invalid offset or length")
            if item.byteorder not in ("little", "big"):
                raise ValueError(f"Field {item.name}: invalid byte order")
            total_bytes += item.length
        if total_bytes > MAX_TOTAL_FIELD_BYTES:
            raise ValueError(f"Sum of field lengths exceeds {MAX_TOTAL_FIELD_BYTES} bytes")

    def to_json(self) -> str:
        self.validate()
        return dump_config_json({"version": 1, **asdict(self)})

    @classmethod
    def from_json(cls, text: str) -> "ProtocolConfig":
        if type(text) is not str:
            raise ValueError("Protocol JSON must be a string")
        value = load_config_json(text, max_bytes=MAX_CONFIG_BYTES, max_depth=16)
        if (
            type(value) is not dict
            or type(value.get("version")) is not int
            or value.pop("version") != 1
        ):
            raise ValueError("Protocol configuration requires version 1")
        unknown = value.keys() - {item.name for item in fields(cls)}
        if unknown:
            raise ValueError(f"Invalid configuration key: {sorted(unknown)[0]}")
        items = value.get("fields", [])
        if type(items) is not list or len(items) > MAX_FIELDS:
            raise ValueError(f"fields must be an array with at most {MAX_FIELDS} entries")
        if any(type(item) is not dict for item in items):
            raise ValueError("Each fields entry must be an object")
        try:
            value["fields"] = [FrameField(**item) for item in items]
            result = cls(**value)
        except TypeError as exc:
            raise ValueError(f"Invalid configuration key: {exc}") from exc
        result.validate()
        return result

    @classmethod
    def modbus_example(cls) -> "ProtocolConfig":
        """Modbus RTU function 03 response, slave 1. CRC follows wire little endian.

        This explicit example uses its byte-count field; it is not a full Modbus
        transaction decoder and does not infer RTU silent intervals.
        """
        return cls(
            name="Modbus RTU slave 1 / function 03 response",
            header="0103",
            length_offset=2,
            length_adjustment=5,
            checksum="modbus_crc16",
            checksum_offset=-2,
            checksum_end=-2,
            fields=[FrameField("slave", 0, 1), FrameField("function", 1, 1)],
        )


@dataclass(frozen=True)
class ParsedField:
    name: str
    offset: int
    length: int
    raw: bytes
    value: int


@dataclass(frozen=True)
class ParsedFrame:
    stream_offset: int
    raw: bytes
    fields: list[ParsedField]


class StreamParser:
    def __init__(self, config: ProtocolConfig):
        config.validate()
        self.config = replace(config, fields=list(config.fields))
        self.header = bytes.fromhex(config.header)
        self.trailer = bytes.fromhex(config.trailer)
        self.buffer = bytearray()
        self.stream_offset = 0
        self.discarded = 0
        self.invalid_frames = 0
        self.last_error = ""
        self._trailer_prefix = [0] * len(self.trailer)
        matched = 0
        for index in range(1, len(self.trailer)):
            while matched and self.trailer[index] != self.trailer[matched]:
                matched = self._trailer_prefix[matched - 1]
            if self.trailer[index] == self.trailer[matched]:
                matched += 1
            self._trailer_prefix[index] = matched
        self._delimiter_scanned = 0
        self._delimiter_match = 0
        self._dropping_delimited = False
        self.delimiter_bytes_scanned = 0
        self._iterating = False
        self._cancel: Event | None = None
        self._work_remaining = MAX_WORK_BYTES

    def _spend(self, amount: int) -> None:
        if self._cancel is not None and self._cancel.is_set():
            raise CancelledError("Protocol parsing cancelled")
        self._work_remaining -= amount
        if self._work_remaining < 0:
            raise ProtocolResourceError(
                f"Protocol work budget exceeded at stream offset {self.stream_offset}; "
                "use smaller input chunks or an explicit trusted iter_feed work budget"
            )

    def _match_byte(self, byte: int, matched: int) -> int:
        self.delimiter_bytes_scanned += 1
        while matched and byte != self.trailer[matched]:
            matched = self._trailer_prefix[matched - 1]
        if byte == self.trailer[matched]:
            matched += 1
        return matched

    def _reset_delimiter(self) -> None:
        self._delimiter_scanned = self._delimiter_match = 0

    def _find_trailer(self) -> int:
        """Incremental KMP: never rescan an entire retained incomplete frame."""
        start = 0 if self._dropping_delimited else len(self.header)
        if self._delimiter_scanned < start:
            self._delimiter_scanned, self._delimiter_match = start, 0
        available = max(0, self._delimiter_scanned - start)
        if self._delimiter_match > available:
            self._delimiter_match = 0
            for byte in self.buffer[start : self._delimiter_scanned]:
                self._delimiter_match = self._match_byte(byte, self._delimiter_match)
        end = min(len(self.buffer), self.config.max_length)
        self._spend(max(0, end - self._delimiter_scanned))
        for position in range(self._delimiter_scanned, end):
            if position % 4096 == 0:
                self._spend(0)
            self._delimiter_match = self._match_byte(self.buffer[position], self._delimiter_match)
            self._delimiter_scanned = position + 1
            if self._delimiter_match == len(self.trailer):
                self._delimiter_match = self._trailer_prefix[-1]
                return position + 1 - len(self.trailer)
        return -1

    def _discard(self, amount: int) -> None:
        del self.buffer[:amount]
        self.stream_offset += amount
        self.discarded += amount
        self._delimiter_scanned = max(0, self._delimiter_scanned - amount)
        available = min(self._delimiter_match, self._delimiter_scanned)
        if available < self._delimiter_match:
            self._delimiter_match = 0
            for byte in self.buffer[self._delimiter_scanned - available : self._delimiter_scanned]:
                self._delimiter_match = self._match_byte(byte, self._delimiter_match)

    def _checksum_ok(self, raw: bytes) -> bool:
        config = self.config
        if config.checksum == "none":
            return True
        width = 2 if config.checksum == "modbus_crc16" else 1
        offset = config.checksum_offset
        if offset < 0:
            offset += len(raw)
        end = config.checksum_end
        if end < 0:
            end += len(raw)
        if not 0 <= offset <= len(raw) - width or not 0 <= config.checksum_start <= end <= len(raw):
            self.last_error = "Checksum offset/range is outside the frame"
            return False
        expected = int.from_bytes(raw[offset : offset + width], config.checksum_byteorder)
        data = raw[config.checksum_start : end]
        if config.checksum == "modbus_crc16":
            actual = modbus_crc(data, cancel=self._cancel)
        elif config.checksum == "sum8":
            actual = sum(data) & 0xFF
        else:
            actual = 0
            for byte in data:
                actual ^= byte
        return actual == expected

    def _parse(self) -> Iterator[ParsedFrame]:
        config = self.config
        while self.buffer:
            self._spend(max(1, len(self.header)))
            if self._dropping_delimited:
                position = self._find_trailer()
                if position >= 0:
                    self._discard(position + len(self.trailer))
                    self._dropping_delimited = False
                    self._reset_delimiter()
                    continue
                if len(self.buffer) < config.max_length:
                    break
                self._discard(max(1, self._delimiter_scanned - self._delimiter_match))
                continue
            if self.header and not self.buffer.startswith(self.header):
                position = self.buffer.find(self.header)
                if position < 0:
                    # Preserve a partial header that may complete in the next feed.
                    keep = min(len(self.header) - 1, len(self.buffer))
                    self._discard(len(self.buffer) - keep)
                    break
                self._discard(position)
            if len(self.buffer) < len(self.header):
                break
            if config.mode == "fixed":
                length = config.fixed_length
            elif config.mode == "length":
                end = config.length_offset + config.length_size
                if len(self.buffer) < end:
                    break
                length = (
                    int.from_bytes(self.buffer[config.length_offset : end], config.byteorder)
                    + config.length_adjustment
                )
                if length < end or length > config.max_length:
                    self.last_error = (
                        f"Invalid frame length {length} at offset {self.stream_offset}"
                    )
                    self.invalid_frames += 1
                    self._discard(1)
                    continue
            else:
                position = self._find_trailer()
                if position < 0:
                    if len(self.buffer) >= config.max_length:
                        self.last_error = "Delimiter not found within maximum frame length"
                        self.invalid_frames += 1
                        if self.header:
                            # Skip noise to the next candidate, retaining partial headers.
                            # A complete valid frame may already be later in this same chunk.
                            candidate = self.buffer.find(self.header, 1)
                            if candidate >= 0:
                                self._discard(candidate)
                            else:
                                keep = min(len(self.header) - 1, len(self.buffer))
                                self._discard(len(self.buffer) - keep)
                                break
                        else:
                            # Without a header, the next delimiter ends this invalid frame.
                            self._dropping_delimited = True
                            self._discard(max(1, self._delimiter_scanned - self._delimiter_match))
                        continue
                    break
                length = position + len(self.trailer)
            if length > config.max_length:
                self.invalid_frames += 1
                self.last_error = f"Frame length {length} exceeds configured maximum"
                self._discard(1)
                continue
            if len(self.buffer) < length:
                break
            self._spend(
                length * (8 if config.checksum == "modbus_crc16" else 1)
                + sum(item.length for item in config.fields)
            )
            raw = bytes(self.buffer[:length])
            reason = ""
            if self.trailer and not raw.endswith(self.trailer):
                reason = "Frame trailer mismatch"
            elif not self._checksum_ok(raw):
                reason = "Checksum failed or checksum range is invalid"
            elif any(item.offset + item.length > len(raw) for item in config.fields):
                reason = "Configured field extends past frame boundary"
            if reason:
                self.last_error = f"{reason} at stream offset {self.stream_offset}"
                self.invalid_frames += 1
                self._discard(1)
                continue
            fields = []
            for item in config.fields:
                data = raw[item.offset : item.offset + item.length]
                fields.append(
                    ParsedField(
                        item.name,
                        item.offset,
                        item.length,
                        data,
                        int.from_bytes(data, item.byteorder, signed=item.signed),
                    )
                )
            result = ParsedFrame(self.stream_offset, raw, fields)
            del self.buffer[:length]
            self.stream_offset += length
            self._reset_delimiter()
            yield result

    def feed(self, data: bytes) -> list[ParsedFrame]:
        """Materialize a bounded batch; errors roll back this call's stream changes.

        Use iter_feed for intentionally larger batches/results. No frame is silently
        dropped when a list budget is exceeded: the original state is restored.
        """
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ValueError("Protocol input must be bytes-like")
        size = data.nbytes if isinstance(data, memoryview) else len(data)
        if size > MAX_FEED_BYTES:
            raise ProtocolResourceError("feed input exceeds 1 MiB; use iter_feed or smaller chunks")
        snapshot = (
            bytes(self.buffer),
            self.stream_offset,
            self.discarded,
            self.invalid_frames,
            self.last_error,
            self._delimiter_scanned,
            self._delimiter_match,
            self._dropping_delimited,
            self.delimiter_bytes_scanned,
        )
        frames: list[ParsedFrame] = []
        field_count, text_bytes = 0, 0
        iterator = self.iter_feed(data)
        try:
            for frame in iterator:
                field_count += len(frame.fields)
                text_bytes += (
                    64
                    + len(frame.raw) * 3
                    + sum(
                        96 + len(item.name.encode("utf-8")) + item.length * 6
                        for item in frame.fields
                    )
                )
                if (
                    len(frames) >= MAX_RESULT_FRAMES
                    or field_count > MAX_RESULT_FIELDS
                    or text_bytes > MAX_RESULT_TEXT_BYTES
                ):
                    raise ProtocolResourceError(
                        "feed result budget exceeded; input was not consumed. "
                        "Use iter_feed or smaller chunks/field layouts"
                    )
                frames.append(frame)
        except Exception:
            (
                buffer,
                self.stream_offset,
                self.discarded,
                self.invalid_frames,
                self.last_error,
                self._delimiter_scanned,
                self._delimiter_match,
                self._dropping_delimited,
                self.delimiter_bytes_scanned,
            ) = snapshot
            self.buffer[:] = buffer
            raise
        finally:
            iterator.close()
        return frames

    def iter_feed(
        self, data: bytes, *, cancel: Event | None = None, max_work_bytes: int = MAX_WORK_BYTES
    ) -> Iterator[ParsedFrame]:
        """Yield frames incrementally; consume/close before feeding this parser again."""
        if self._iterating:
            raise ValueError("A parser iterator is already active; consume or close it first")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ValueError("Protocol input must be bytes-like")
        _integer(max_work_bytes, "max_work_bytes", 1, 1024 * 1024 * 1024)
        if isinstance(data, memoryview):
            if not data.contiguous:
                raise ValueError("Protocol memoryview input must be contiguous")
            data = data.cast("B")
        self._iterating = True
        self._cancel, self._work_remaining = cancel, max_work_bytes
        try:
            self._spend(0)
            yield from self._parse()
            step = min(65536, max(1, self.config.max_buffer // 2))
            for position in range(0, len(data), step):
                self._spend(0)
                self.buffer.extend(data[position : position + step])
                yield from self._parse()
                if len(self.buffer) > self.config.max_buffer:
                    self.last_error = "Input buffer exceeded its limit; oldest bytes discarded"
                    self._discard(len(self.buffer) - self.config.max_buffer)
        finally:
            self._iterating = False
            self._cancel = None
