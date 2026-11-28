"""Unsigned register arithmetic with explicit masks and unknown-bit semantics."""

import re
from dataclasses import dataclass

WIDTHS = (8, 16, 32, 64)
ACCESS = ("RW", "RO", "W1C", "W1S", "WO")


def parse_int(text: str | int) -> int:
    """Parse decimal or an explicitly prefixed binary/octal/hex integer."""
    if isinstance(text, int):
        return text
    value = text.strip().replace("_", "")
    if not value or not re.fullmatch(
        r"[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|0[oO][0-7]+|[0-9]+)", value
    ):
        raise ValueError(f"Invalid integer: {text!r}")
    return int(value, 0 if value.lstrip("+-").lower().startswith(("0x", "0b", "0o")) else 10)


def validate_value(value: int, width: int) -> None:
    if width not in WIDTHS:
        raise ValueError("Register width must be 8, 16, 32 or 64 bits")
    if not 0 <= value < 1 << width:
        raise ValueError(f"Value {value} is outside unsigned {width}-bit range")


def field_mask(high: int, low: int, width: int = 32) -> int:
    validate_value(0, width)
    if not 0 <= low <= high < width:
        raise ValueError(f"Invalid field [{high}:{low}] for {width}-bit register")
    return ((1 << (high - low + 1)) - 1) << low


def encode_field(value: int, high: int, low: int, width: int = 32) -> int:
    field_mask(high, low, width)
    if not 0 <= value < 1 << (high - low + 1):
        raise ValueError(f"Field value {value} overflows [{high}:{low}]")
    return value << low


def update_field(original: int, value: int, high: int, low: int, width: int = 32) -> int:
    validate_value(original, width)
    return (original & ~field_mask(high, low, width)) | encode_field(value, high, low, width)


def extract_field(original: int, high: int, low: int, width: int = 32) -> int:
    validate_value(original, width)
    return (original & field_mask(high, low, width)) >> low


@dataclass(frozen=True)
class RegisterField:
    name: str
    high: int
    low: int
    default: int = 0
    access: str = "RW"
    description: str = ""

    def validate(self, width: int) -> None:
        encode_field(self.default, self.high, self.low, width)
        if self.access not in ACCESS:
            raise ValueError(f"Unknown access attribute: {self.access}")


@dataclass(frozen=True)
class RegisterWrite:
    address: int
    mask: int
    field_value: int
    result: int | None = None
    access: str = "RW"


EXPRESSION = re.compile(r"\s*(\S+)\s*<\s*(\d+)\s*(?::\s*(\d+)\s*)?>\s*=\s*(\S+)\s*")


def parse_expressions(
    text: str, width: int = 32, originals: dict[int, int] | None = None, access: str = "RW"
) -> list[RegisterWrite]:
    """Merge nonoverlapping fields by address. Missing originals remain unknown."""
    validate_value(0, width)
    if access not in ACCESS:
        raise ValueError(f"Unknown access attribute: {access}")
    merged: dict[int, tuple[int, int]] = {}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = EXPRESSION.fullmatch(line)
        if match is None:
            raise ValueError(f"Line {lineno}: invalid expression {raw!r}")
        try:
            address = parse_int(match[1])
            if not 0 <= address < 1 << 64:
                raise ValueError("Address is outside unsigned 64-bit range")
            high, low = int(match[2]), int(match[3] or match[2])
            mask = field_mask(high, low, width)
            encoded = encode_field(parse_int(match[4]), high, low, width)
            previous_mask, previous_value = merged.get(address, (0, 0))
            if previous_mask & mask:
                raise ValueError(
                    f"Overlapping field at 0x{address:X}, conflict mask 0x{previous_mask & mask:X}"
                )
            merged[address] = (previous_mask | mask, previous_value | encoded)
        except ValueError as exc:
            raise ValueError(f"Line {lineno}: {exc}") from exc
    writes = []
    for address, (mask, value) in merged.items():
        original = (originals or {}).get(address)
        if original is not None:
            validate_value(original, width)
        result = None if original is None else (original & ~mask) | value
        writes.append(RegisterWrite(address, mask, value, result, access))
    return writes


def render_writes(writes: list[RegisterWrite], width: int = 32, format: str = "detailed") -> str:
    validate_value(0, width)
    if format not in ("pairs", "detailed", "c"):
        raise ValueError(f"Unknown output format: {format}")
    output = []
    digits = width // 4
    suffix = "ULL" if width == 64 else "U"
    for item in writes:
        value = item.field_value
        if format == "pairs":
            output.append(f"0x{item.address:04X} 0x{value:0{digits}X}")
        elif format == "c":
            if item.access != "RW":
                raise ValueError(
                    f"Cannot generate generic read-modify-write for {item.access} "
                    f"register at 0x{item.address:X}"
                )
            output.append(
                f"/* Address 0x{item.address:04X}; verify hardware access semantics. */\n"
                f"reg = (reg & ~0x{item.mask:0{digits}X}{suffix}) | "
                f"0x{value:0{digits}X}{suffix};"
            )
        else:
            result = (
                "unknown (original register value not supplied)"
                if item.result is None
                else f"0x{item.result:0{digits}X}"
            )
            output.append(
                f"Address:       0x{item.address:04X}\nMask:          0x{item.mask:0{digits}X}\n"
                f"Field encoding:0x{value:0{digits}X}\nFull register: {result}\n"
                f"Access:        {item.access}"
            )
    return "\n\n".join(output)
