import json
from dataclasses import replace

import pytest

from embedded_toolkit.core.protocol import FrameField, ProtocolConfig, StreamParser, modbus_crc


def test_modbus_reference():
    assert modbus_crc(b"123456789") == 0x4B37
    parser = StreamParser(ProtocolConfig.modbus_example())
    data = bytes.fromhex("01 03 02 00 2A")
    packet = data + modbus_crc(data).to_bytes(2, "little")
    frames = parser.feed(packet[:3]) + parser.feed(packet[3:])
    assert len(frames) == 1
    assert frames[0].raw == packet
    assert frames[0].fields[1].value == 3


def test_half_glued_noise_checksum_and_resync():
    parser = StreamParser(ProtocolConfig())
    good = bytes.fromhex("AA 55 02 10 20 31")
    bad = good[:-1] + b"\x00"
    assert parser.feed(b"noise\xaa") == []
    frames = parser.feed(good[1:] + bad + good + good[:2])
    assert len(frames) == 2
    assert frames[0].stream_offset == 5
    assert parser.invalid_frames >= 1
    assert parser.discarded >= 11
    assert parser.feed(good[2:])[0].raw == good


def test_fixed_fields_signed_and_big_endian():
    config = ProtocolConfig(
        header="AA",
        mode="fixed",
        fixed_length=4,
        checksum="none",
        fields=[FrameField("value", 1, 2, "big", True)],
    )
    frame = StreamParser(config).feed(bytes.fromhex("AA FF FE 00"))[0]
    assert frame.fields[0].value == -2
    assert frame.fields[0].offset == 1
    assert frame.fields[0].raw == b"\xff\xfe"


def test_delimiter_and_limits():
    config = ProtocolConfig(
        header="AA",
        trailer="0D0A",
        mode="delimiter",
        checksum="none",
        fields=[],
        max_length=8,
        max_buffer=8,
    )
    parser = StreamParser(config)
    assert parser.feed(bytes.fromhex("AA 01 0D")) == []
    assert parser.feed(b"\n")[0].raw == bytes.fromhex("AA010D0A")
    assert parser.feed(b"\xaa" + b"x" * 1000 + b"\xaa\x01\r\n")[-1].raw == b"\xaa\x01\r\n"
    assert len(parser.buffer) <= 8
    assert parser.invalid_frames > 0


def test_abnormal_length_and_trailer():
    config = ProtocolConfig(max_length=16, max_buffer=32)
    parser = StreamParser(config)
    good = bytes.fromhex("AA5502102031")
    assert parser.feed(bytes.fromhex("AA55FF") + good)[0].raw == good
    assert "Invalid frame length" in parser.last_error
    config = replace(config, mode="fixed", fixed_length=4, trailer="FF", checksum="none", fields=[])
    parser = StreamParser(config)
    assert parser.feed(bytes.fromhex("AA550000AA5500FF"))[0].raw[-1] == 255
    assert parser.invalid_frames == 1


def test_xor_checksum_and_invalid_ranges():
    config = ProtocolConfig(
        header="",
        mode="fixed",
        fixed_length=3,
        checksum="xor8",
        checksum_offset=2,
        checksum_start=0,
        checksum_end=2,
        fields=[],
    )
    assert len(StreamParser(config).feed(b"\x10\x20\x30")) == 1
    parser = StreamParser(replace(config, checksum_offset=10))
    assert not parser.feed(b"\x10\x20\x30")
    assert parser.invalid_frames == 1
    parser = StreamParser(replace(config, fields=[FrameField("too_far", 4, 1)]))
    assert not parser.feed(b"\x10\x20\x30")
    assert "field" in parser.last_error


@pytest.mark.parametrize(
    "changes",
    [
        {"header": "not hex"},
        {"mode": "unknown"},
        {"byteorder": "bad"},
        {"checksum_byteorder": "bad"},
        {"max_length": 0},
        {"max_buffer": 10},
        {"max_length": 1, "max_buffer": 2},
        {"fixed_length": 0, "mode": "fixed"},
        {"length_offset": 0},
        {"length_size": 3},
        {"mode": "delimiter"},
        {"checksum": "bad"},
        {"fields": [FrameField("", 0, 1)]},
        {"fields": [FrameField("x", 0, 1), FrameField("x", 1, 1)]},
        {"fields": [FrameField("x", -1, 1)]},
        {"fields": [FrameField("x", 0, 1, "bad")]},
    ],
)
def test_invalid_configs(changes):
    with pytest.raises(ValueError):
        StreamParser(replace(ProtocolConfig(), **changes))


def test_json_roundtrip_and_validation():
    config = ProtocolConfig.modbus_example()
    assert ProtocolConfig.from_json(config.to_json()) == config
    with pytest.raises(ValueError, match="version"):
        ProtocolConfig.from_json("{}")
    value = json.loads(config.to_json())
    value["surprise"] = True
    with pytest.raises(ValueError, match="key"):
        ProtocolConfig.from_json(json.dumps(value))
    assert StreamParser(config).feed(b"") == []


def test_length_big_endian_and_empty_header():
    config = ProtocolConfig(
        header="",
        mode="length",
        length_offset=0,
        length_size=2,
        length_adjustment=2,
        byteorder="big",
        checksum="none",
        fields=[],
        max_length=16,
        max_buffer=32,
    )
    parser = StreamParser(config)
    assert parser.feed(b"\0") == []
    assert parser.feed(b"\x02\x10\x20")[0].raw == b"\0\x02\x10\x20"
