"""Bounded incremental binary frame parsing with explicit wire-format rules."""

import json
from dataclasses import asdict, dataclass, field


def modbus_crc(data: bytes) -> int:
    value = 0xFFFF
    for byte in data:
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
        try:
            header = bytes.fromhex(self.header)
            trailer = bytes.fromhex(self.trailer)
        except ValueError as exc:
            raise ValueError(f"Header/trailer HEX is invalid: {exc}") from exc
        if self.mode not in ("fixed", "length", "delimiter"):
            raise ValueError("Frame mode must be fixed, length or delimiter")
        if self.byteorder not in ("little", "big") or self.checksum_byteorder not in (
            "little",
            "big",
        ):
            raise ValueError("Byte order must be little or big")
        if not 1 <= self.max_length <= 16 * 1024 * 1024:
            raise ValueError("Maximum frame length must be 1–16777216")
        if not self.max_length <= self.max_buffer <= 32 * 1024 * 1024:
            raise ValueError("Buffer limit must be at least max_length and at most 32 MiB")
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
        names: set[str] = set()
        for item in self.fields:
            if not item.name or item.name in names:
                raise ValueError("Field names must be nonempty and unique")
            names.add(item.name)
            if item.offset < 0 or item.length <= 0 or item.offset + item.length > self.max_length:
                raise ValueError(f"Field {item.name}: invalid offset or length")
            if item.byteorder not in ("little", "big"):
                raise ValueError(f"Field {item.name}: invalid byte order")

    def to_json(self) -> str:
        self.validate()
        return json.dumps({"version": 1, **asdict(self)}, indent=2, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "ProtocolConfig":
        value = json.loads(text)
        if not isinstance(value, dict) or value.pop("version", None) != 1:
            raise ValueError("Protocol configuration requires version 1")
        try:
            value["fields"] = [FrameField(**item) for item in value.get("fields", [])]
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
        self.config = config
        self.header = bytes.fromhex(config.header)
        self.trailer = bytes.fromhex(config.trailer)
        self.buffer = bytearray()
        self.stream_offset = 0
        self.discarded = 0
        self.invalid_frames = 0
        self.last_error = ""

    def _discard(self, amount: int) -> None:
        del self.buffer[:amount]
        self.stream_offset += amount
        self.discarded += amount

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
            actual = modbus_crc(data)
        elif config.checksum == "sum8":
            actual = sum(data) & 0xFF
        else:
            actual = 0
            for byte in data:
                actual ^= byte
        return actual == expected

    def _parse(self) -> list[ParsedFrame]:
        frames: list[ParsedFrame] = []
        config = self.config
        while self.buffer:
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
                position = self.buffer.find(self.trailer, len(self.header))
                if position < 0:
                    if len(self.buffer) >= config.max_length:
                        self.last_error = "Delimiter not found within maximum frame length"
                        self.invalid_frames += 1
                        self._discard(1)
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
            frames.append(ParsedFrame(self.stream_offset, raw, fields))
            del self.buffer[:length]
            self.stream_offset += length
        return frames

    def feed(self, data: bytes) -> list[ParsedFrame]:
        # Feed huge input in pieces so even hostile feeds cannot grow internal cache.
        frames: list[ParsedFrame] = []
        step = max(1, self.config.max_buffer // 2)
        for position in range(0, len(data), step):
            self.buffer.extend(data[position : position + step])
            frames.extend(self._parse())
            if len(self.buffer) > self.config.max_buffer:
                self.last_error = "Input buffer exceeded its limit; oldest bytes discarded"
                self._discard(len(self.buffer) - self.config.max_buffer)
        return frames
