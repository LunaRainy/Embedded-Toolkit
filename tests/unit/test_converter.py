import pytest

from embedded_toolkit.core.converter import (
    bit_operation,
    decode_data,
    encode_data,
    float_view,
    generate_bytes,
    integer_view,
    storage_units,
)


@pytest.mark.parametrize("width", [8, 16, 32, 64])
def test_integer_boundaries(width):
    assert integer_view(0, width)["unsigned"] == 0
    largest = (1 << width) - 1
    assert integer_view(largest, width)["signed"] == -1
    result = integer_view(-1, width, True)
    assert result["HEX"] == "0x" + "F" * (width // 4)
    assert result["sign_magnitude"] == "1" + "0" * (width - 2) + "1"
    assert result["ones_complement"] == "1" * (width - 1) + "0"
    assert result["twos_complement"] == "1" * width
    smallest = integer_view(-(1 << (width - 1)), width, True)
    assert smallest["sign_magnitude"] is None
    assert smallest["ones_complement"] is None
    assert integer_view((1 << (width - 1)) - 1, width, True)["signed"] == (1 << (width - 1)) - 1
    for number, signed in [
        (largest + 1, False),
        (-1, False),
        (1 << (width - 1), True),
        (-(1 << (width - 1)) - 1, True),
    ]:
        with pytest.raises(ValueError):
            integer_view(number, width, signed)


def test_integer_endianness_and_invalid_configuration():
    assert integer_view(0x1234, 16, byteorder="big")["bytes"] == "12 34"
    assert integer_view(0x1234, 16)["bytes"] == "34 12"
    with pytest.raises(ValueError):
        integer_view(0, 7)
    with pytest.raises(ValueError):
        integer_view(0, 8, byteorder="native")


@pytest.mark.parametrize(
    "operation,expected", [("AND", 0), ("OR", 255), ("XOR", 255), ("NOT", 170)]
)
def test_boolean_operations(operation, expected):
    assert bit_operation(0x55, operation, 0xAA, 8) == expected


def test_shift_overflow_is_rejected():
    assert bit_operation(3, "SHL", 2, 8) == 12
    assert bit_operation(255, "SHR", 4, 8) == 15
    for op, value in [("SHL", 8), ("SHL", -1), ("SHR", 8), ("FOO", 1)]:
        with pytest.raises(ValueError):
            bit_operation(1, op, value, 8)
    with pytest.raises(ValueError):
        bit_operation(128, "SHL", 1, 8)
    with pytest.raises(ValueError):
        bit_operation(1, "AND", 256, 8)


@pytest.mark.parametrize(
    "mode,text,data",
    [
        ("UTF-8", "中文", "中文".encode()),
        ("ASCII", "ABC", b"ABC"),
        ("HEX", "00 FF 12", b"\0\xff\x12"),
        ("Base64", "AP8S", b"\0\xff\x12"),
        ("Text", "A", b"A"),
    ],
)
def test_encoding_roundtrip(mode, text, data):
    assert decode_data(text, mode) == data
    assert encode_data(data, mode) == text


def test_custom_encoding_and_code_generation():
    assert decode_data("中文", "Text", "gb18030") == "中文".encode("gb18030")
    assert encode_data("中文".encode("gb18030"), "Text", "gb18030") == "中文"
    assert encode_data(b"\x01\x02\x03\x04", "C") == "uint8_t data[] = {0x01, 0x02, 0x03, 0x04};"
    assert encode_data(b"\x01\x02\x03\x04", "Python") == 'data = bytes.fromhex("01 02 03 04")'
    assert decode_data("", "HEX") == b""


@pytest.mark.parametrize(
    "text,mode",
    [
        ("0G", "HEX"),
        ("1", "HEX"),
        ("$", "Base64"),
        ("AA", "Base64"),
        ("中", "ASCII"),
        ("", "Unknown"),
    ],
)
def test_invalid_encoded_data(text, mode):
    with pytest.raises(ValueError):
        decode_data(text, mode)
    with pytest.raises(ValueError):
        encode_data(b"\xff", "Unknown")


@pytest.mark.parametrize(
    "width,order,expected",
    [
        (32, "big", "3F 80 00 00"),
        (32, "little", "00 00 80 3F"),
        (64, "big", "3F F0 00 00 00 00 00 00"),
        (64, "little", "00 00 00 00 00 00 F0 3F"),
    ],
)
def test_ieee754_roundtrip(width, order, expected):
    result = float_view("1.0", width, order)
    assert result["hex_bytes"] == expected
    assert result["classification"] == "Finite"
    assert float_view(expected, width, order, True)["value"] == "1.0"


def test_ieee_special_values_and_failures():
    assert float_view("nan")["classification"] == "NaN"
    assert float_view("inf")["classification"] == "Infinity"
    assert float_view("-0.0")["sign"] == 1
    for text, width, order, from_hex in [
        ("1", 16, "little", False),
        ("1", 32, "native", False),
        ("1e100", 32, "little", False),
        ("00", 32, "little", True),
        ("bad", 32, "little", False),
    ]:
        with pytest.raises(ValueError):
            float_view(text, width, order, from_hex)


def test_storage_units():
    assert storage_units("1", "MiB", "B") == 1048576
    assert storage_units("8", "bit", "B") == 1
    assert storage_units("1", "MB", "KiB") == 976.5625
    for value in ("-1", "nan", "inf"):
        with pytest.raises(ValueError):
            storage_units(value, "B", "MiB")
    with pytest.raises(ValueError):
        storage_units("1", "Wrong", "B")
    with pytest.raises(ValueError, match="exceeds"):
        storage_units("1e308", "GB", "B")
    assert storage_units("1e308", "GB", "GB") == 1e308


def test_generated_sequences_are_not_silently_truncated():
    assert generate_bytes(1, 1, 4) == b"\x01\x02\x03\x04"
    assert generate_bytes(255, -1, 4) == b"\xff\xfe\xfd\xfc"
    assert generate_bytes(1000, 1, 0) == b""
    for start, step, count in [(0, 1, -1), (0, 1, 1000001), (255, 1, 2), (0, -1, 2), (-1, 1, 1)]:
        with pytest.raises(ValueError):
            generate_bytes(start, step, count)
