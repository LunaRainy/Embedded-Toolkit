import pytest

from embedded_toolkit.core.registers import (
    RegisterField,
    encode_field,
    extract_field,
    field_mask,
    parse_expressions,
    parse_int,
    render_writes,
    update_field,
    validate_value,
)


@pytest.mark.parametrize(
    "text,value",
    [
        ("0xF", 15),
        ("0b1111", 15),
        ("0o17", 15),
        ("015", 15),
        (" -23 ", -23),
        (12, 12),
        ("1_024", 1024),
    ],
)
def test_integer_parse(text, value):
    assert parse_int(text) == value


@pytest.mark.parametrize("text", ["", "0x", "__import__('os')", "3+4", "0b102", "1.5", "12z"])
def test_integer_rejects_expression(text):
    with pytest.raises(ValueError):
        parse_int(text)


@pytest.mark.parametrize(
    "line,expected",
    [
        ("0x0220<19:16>=15", "0x0220 0x000F0000"),
        ("0x0220<19:16>=1", "0x0220 0x00010000"),
        ("0x0224<3>=1", "0x0224 0x00000008"),
        ("0x0220<19:16>=0xF", "0x0220 0x000F0000"),
        ("0x0220<19:16>=0b1111", "0x0220 0x000F0000"),
    ],
)
def test_acceptance_vectors(line, expected):
    writes = parse_expressions(line)
    assert render_writes(writes, format="pairs") == expected
    assert writes[0].result is None


def test_read_modify_write_and_extraction():
    assert update_field(0xFFFFFFFF, 0, 19, 16) == 0xFFF0FFFF
    assert extract_field(0x12345678, 19, 16) == 4
    assert field_mask(63, 0, 64) == (1 << 64) - 1
    assert update_field(0, (1 << 64) - 1, 63, 0, 64) == (1 << 64) - 1
    assert update_field(0xFF, 0, 0, 0, 8) == 0xFE
    assert extract_field(0xFF, 7, 0, 8) == 255


def test_merge_and_unknown_original():
    writes = parse_expressions(
        "# comment\n\n0x220<3:0>=5\n0x220<7:4>=0xA\n0x224<0>=0", originals={0x220: 0xFFFFFF00}
    )
    assert writes[0].mask == 255
    assert writes[0].field_value == 0xA5
    assert writes[0].result == 0xFFFFFFA5
    assert writes[1].result is None
    detailed = render_writes(writes)
    assert "unknown" in detailed
    assert "Full register: 0xFFFFFFA5" in detailed


@pytest.mark.parametrize(
    "line",
    [
        "0x220<3:0>=16",
        "0x220<3:0>=-1",
        "0x220<0:3>=1",
        "0x220<32>=1",
        "-1<0>=1",
        "0x10000000000000000<0>=1",
        "hello",
        "0x220<3:0>=0\n0x220<2>=1",
    ],
)
def test_invalid_expression_reports_line(line):
    with pytest.raises(ValueError, match="Line"):
        parse_expressions(line)


def test_configuration_boundaries():
    for width, value in [(7, 0), (8, 256), (32, -1)]:
        with pytest.raises(ValueError):
            validate_value(value, width)
    with pytest.raises(ValueError):
        field_mask(1, -1)
    with pytest.raises(ValueError):
        encode_field(8, 1, 0)
    with pytest.raises(ValueError):
        parse_expressions("", access="INVALID")
    with pytest.raises(ValueError):
        parse_expressions("0<0>=1", originals={0: -1})
    assert parse_expressions("# only comment") == []


def test_c_output_special_access_and_64bit():
    text = render_writes(parse_expressions("0x220<19:16>=15"), format="c")
    assert "reg = (reg & ~0x000F0000U) | 0x000F0000U;" in text
    assert "ULL" in render_writes(parse_expressions("0<63>=1", 64), 64, "c")
    for access in ("RO", "W1C", "WO", "W1S"):
        writes = parse_expressions("0<0>=1", access=access)
        assert access in render_writes(writes)
        with pytest.raises(ValueError, match="generic"):
            render_writes(writes, format="c")
    with pytest.raises(ValueError):
        render_writes([], format="invalid")


def test_register_field_validation():
    RegisterField("MODE", 3, 0, 15, "RW").validate(32)
    with pytest.raises(ValueError):
        RegisterField("MODE", 3, 0, 16).validate(32)
    with pytest.raises(ValueError):
        RegisterField("MODE", 3, 0, access="INVALID").validate(32)
