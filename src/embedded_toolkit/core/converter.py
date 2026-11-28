"""Explicit width/endianness data conversions, without expression execution."""

import base64
import binascii
import math
import struct


def integer_view(value: int, width: int, signed: bool = False, byteorder: str = "little") -> dict:
    if width not in (8, 16, 32, 64):
        raise ValueError("Integer width must be 8, 16, 32 or 64")
    if byteorder not in ("little", "big"):
        raise ValueError("Byte order must be little or big")
    lower, upper = (
        (-(1 << (width - 1)), (1 << (width - 1)) - 1) if signed else (0, (1 << width) - 1)
    )
    if not lower <= value <= upper:
        raise ValueError(
            f"Value {value} is outside {'signed' if signed else 'unsigned'} "
            f"{width}-bit range [{lower}, {upper}]"
        )
    unsigned = value & ((1 << width) - 1)
    interpreted_signed = unsigned - (1 << width) if unsigned & (1 << (width - 1)) else unsigned
    magnitude = abs(value)
    sign_bit = 1 << (width - 1) if value < 0 else 0
    sign_magnitude = None if magnitude >= 1 << (width - 1) else sign_bit | magnitude
    ones = (
        None
        if sign_magnitude is None
        else ((~magnitude) & ((1 << width) - 1) if value < 0 else value)
    )
    return {
        "unsigned": unsigned,
        "signed": interpreted_signed,
        "BIN": f"0b{unsigned:0{width}b}",
        "OCT": oct(unsigned),
        "DEC": str(value),
        "HEX": f"0x{unsigned:0{width // 4}X}",
        "sign_magnitude": None if sign_magnitude is None else f"{sign_magnitude:0{width}b}",
        "ones_complement": None if ones is None else f"{ones:0{width}b}",
        "twos_complement": f"{unsigned:0{width}b}",
        "bytes": unsigned.to_bytes(width // 8, byteorder).hex(" ").upper(),
        "byteorder": byteorder,
        "width": width,
    }


def bit_operation(left: int, operation: str, right: int, width: int) -> int:
    integer_view(left, width)
    if operation in ("AND", "OR", "XOR"):
        integer_view(right, width)
        return {"AND": left & right, "OR": left | right, "XOR": left ^ right}[operation]
    if operation == "NOT":
        return (~left) & ((1 << width) - 1)
    if operation not in ("SHL", "SHR"):
        raise ValueError(f"Unknown bit operation: {operation}")
    if not 0 <= right < width:
        raise ValueError(f"Shift count must be in [0, {width - 1}]")
    result = left << right if operation == "SHL" else left >> right
    integer_view(result, width)
    return result


def decode_data(text: str, mode: str, encoding: str = "utf-8") -> bytes:
    if mode == "HEX":
        try:
            return bytes.fromhex(text)
        except ValueError as exc:
            raise ValueError(f"Invalid HEX input: {exc}") from exc
    if mode == "Base64":
        try:
            return base64.b64decode(text, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError(f"Invalid Base64 input: {exc}") from exc
    if mode in ("ASCII", "UTF-8", "Text"):
        return text.encode({"ASCII": "ascii", "UTF-8": "utf-8"}.get(mode, encoding))
    raise ValueError(f"Unknown input mode: {mode}")


def encode_data(data: bytes, mode: str, encoding: str = "utf-8") -> str:
    if mode == "HEX":
        return data.hex(" ").upper()
    if mode == "Base64":
        return base64.b64encode(data).decode("ascii")
    if mode in ("ASCII", "UTF-8", "Text"):
        return data.decode({"ASCII": "ascii", "UTF-8": "utf-8"}.get(mode, encoding))
    if mode == "C":
        return "uint8_t data[] = {" + ", ".join(f"0x{byte:02X}" for byte in data) + "};"
    if mode == "Python":
        return f'data = bytes.fromhex("{data.hex(" ").upper()}")'
    raise ValueError(f"Unknown output mode: {mode}")


def float_view(
    text: str, width: int = 32, byteorder: str = "little", from_hex: bool = False
) -> dict:
    if width not in (32, 64) or byteorder not in ("little", "big"):
        raise ValueError("Float width must be 32/64 and byte order little/big")
    format = ("<" if byteorder == "little" else ">") + ("f" if width == 32 else "d")
    if from_hex:
        data = decode_data(text, "HEX")
        if len(data) != width // 8:
            raise ValueError(f"Float{width} requires exactly {width // 8} bytes")
        value = struct.unpack(format, data)[0]
    else:
        value = float(text)
        try:
            data = struct.pack(format, value)
        except (OverflowError, struct.error) as exc:
            raise ValueError(f"Value does not fit Float{width}: {text}") from exc
        value = struct.unpack(format, data)[0]
    bits = int.from_bytes(data, byteorder)
    exponent_bits = 8 if width == 32 else 11
    fraction_bits = width - exponent_bits - 1
    return {
        "value": repr(value),
        "hex_bytes": data.hex(" ").upper(),
        "bits": f"{bits:0{width}b}",
        "sign": bits >> (width - 1),
        "exponent": (bits >> fraction_bits) & ((1 << exponent_bits) - 1),
        "fraction": bits & ((1 << fraction_bits) - 1),
        "classification": "NaN"
        if math.isnan(value)
        else "Infinity"
        if math.isinf(value)
        else "Finite",
    }


UNITS = {
    "B": 1,
    "KB": 1000,
    "MB": 1000**2,
    "GB": 1000**3,
    "KiB": 1024,
    "MiB": 1024**2,
    "GiB": 1024**3,
    "bit": 0.125,
}


def storage_units(text: str, source: str, target: str) -> float:
    if source not in UNITS or target not in UNITS:
        raise ValueError("Unknown storage unit")
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise ValueError("Storage size must be finite and nonnegative")
    result = value * (UNITS[source] / UNITS[target])
    if not math.isfinite(result):
        raise ValueError("Converted storage size exceeds the supported numeric range")
    return result


def generate_bytes(start: int, step: int, count: int) -> bytes:
    if not 0 <= count <= 1_000_000:
        raise ValueError("Byte count must be between 0 and 1000000")
    if count and (
        min(start, start + step * (count - 1)) < 0 or max(start, start + step * (count - 1)) > 255
    ):
        raise ValueError("Generated sequence exceeds byte range [0, 255]")
    return bytes(start + step * index for index in range(count))
