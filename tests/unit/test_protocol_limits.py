import json
from dataclasses import replace
from threading import Event

import pytest

from embedded_toolkit.core import protocol
from embedded_toolkit.core.files import CancelledError
from embedded_toolkit.core.protocol import (
    FrameField,
    ProtocolConfig,
    ProtocolResourceError,
    StreamParser,
    modbus_crc,
)


def config_json(**changes):
    value = json.loads(ProtocolConfig().to_json())
    value.update(changes)
    return json.dumps(value)


def tiny_config(**changes):
    config = ProtocolConfig(
        header="",
        mode="fixed",
        fixed_length=1,
        checksum="none",
        fields=[],
        max_length=8,
        max_buffer=16,
    )
    return replace(config, **changes)


@pytest.mark.parametrize(
    "name",
    [
        "fixed_length",
        "length_offset",
        "length_size",
        "length_adjustment",
        "checksum_offset",
        "checksum_start",
        "checksum_end",
        "max_length",
        "max_buffer",
    ],
)
@pytest.mark.parametrize("value", [True, 1.0, "1", None])
def test_numeric_schema_rejects_non_integer_and_boolean(name, value):
    with pytest.raises(ValueError, match=name):
        ProtocolConfig.from_json(config_json(**{name: value}))


@pytest.mark.parametrize(
    "name", ["name", "header", "trailer", "mode", "byteorder", "checksum", "checksum_byteorder"]
)
@pytest.mark.parametrize("value", [True, 1, [], None])
def test_text_schema_rejects_non_strings(name, value):
    with pytest.raises(ValueError, match=name):
        ProtocolConfig.from_json(config_json(**{name: value}))


@pytest.mark.parametrize(
    "name,value",
    [
        ("offset", 0.0),
        ("offset", True),
        ("offset", None),
        ("length", 1.0),
        ("length", True),
        ("name", []),
        ("signed", "false"),
        ("signed", 0),
        ("signed", None),
        ("byteorder", False),
    ],
)
def test_field_schema_prevents_delayed_slice_failures_and_silent_signedness(name, value):
    field = {"name": "value", "offset": 0, "length": 1, "signed": False}
    field[name] = value
    with pytest.raises(ValueError, match="fields"):
        ProtocolConfig.from_json(config_json(fields=[field]))


@pytest.mark.parametrize("version", [True, 1.0, "1", None])
def test_version_must_be_exact_integer(version):
    with pytest.raises(ValueError, match="version"):
        ProtocolConfig.from_json(config_json(version=version))


@pytest.mark.parametrize(
    "text",
    [
        None,
        b"{}",
        {},
        "[]",
        '{"version":1,"version":1}',
        '{"version":1,"fixed_length":NaN}',
        '{"version":1,"fixed_length":1e999}',
        '{"version":1,"name":"\\ud800"}',
        "[" * 17 + "0" + "]" * 17,
        " " * (1024 * 1024 + 1),
    ],
)
def test_bounded_strict_json(text):
    with pytest.raises(ValueError):
        ProtocolConfig.from_json(text)


@pytest.mark.parametrize(
    "fields",
    [{}, None, [1], [None], [{"surprise": True}], [{"name": "v", "offset": 0, "length": 1}] * 129],
)
def test_field_array_shape_and_count(fields):
    with pytest.raises(ValueError):
        ProtocolConfig.from_json(config_json(fields=fields))


def test_text_marker_field_and_total_data_budgets():
    for changes in (
        {"name": "x" * 257},
        {"header": "AA" * 4097},
        {"trailer": " " * 12289},
        {"header": "x" * 12289},
    ):
        with pytest.raises(ValueError):
            replace(ProtocolConfig(), **changes).validate()
    for item in (
        FrameField("中" * 43, 0, 1),
        FrameField("v\nspoof", 0, 1),
        FrameField("v", 0, 1025),
    ):
        with pytest.raises(ValueError):
            replace(ProtocolConfig(), fields=[item]).validate()
    with pytest.raises(ValueError, match="Sum of field lengths"):
        replace(
            ProtocolConfig(), fields=[FrameField(f"f{i}", 0, 1024) for i in range(17)]
        ).validate()
    with pytest.raises(ValueError, match="FrameField"):
        replace(ProtocolConfig(), fields=[{}]).validate()
    with pytest.raises(ValueError, match="surrogate"):
        replace(ProtocolConfig(), name="\ud800").validate()


@pytest.mark.parametrize(
    "header,trailer", [(b"", b"\n"), (b"H", b"END"), (b"~", b"~"), (b"ABAB", b"ABAB")]
)
def test_every_split_preserves_valid_delimiter_frames_and_equal_boundaries(header, trailer):
    config = tiny_config(
        header=header.hex(), trailer=trailer.hex(), mode="delimiter", max_length=32, max_buffer=64
    )
    frame = header + b"ok" + trailer
    data = frame + frame
    for split in range(len(data) + 1):
        parser = StreamParser(config)
        frames = parser.feed(data[:split]) + parser.feed(data[split:])
        assert [item.raw for item in frames] == [frame, frame]
        assert [item.stream_offset for item in frames] == [0, len(frame)]
        assert not parser.buffer


@pytest.mark.parametrize("header", [b"", b"H", b"ABAB"])
@pytest.mark.parametrize("chunk", [1, 2, 7, 31, 4096])
def test_oversize_noise_resync_keeps_complete_and_partial_valid_frames(header, chunk):
    trailer = b"END"
    config = tiny_config(
        header=header.hex(), trailer=trailer.hex(), mode="delimiter", max_length=12, max_buffer=8192
    )
    frame = header + b"ok" + trailer
    noise = header + b"x" * 93 + (trailer if not header else b"")
    data = noise + frame + frame
    parser = StreamParser(config)
    frames = []
    for position in range(0, len(data), chunk):
        frames.extend(parser.feed(data[position : position + chunk]))
    assert [item.raw for item in frames] == [frame, frame]
    assert frames[0].stream_offset == len(noise)
    assert parser.invalid_frames >= 1
    assert not parser.buffer


@pytest.mark.parametrize(
    "header,trailer", [(b"", b"\n"), (b"A", b"\n"), (b"A", b"AAAAAB"), (b"", b"AAAAAB")]
)
def test_delimiter_scans_are_linear_for_adversarial_noise(header, trailer):
    size = 262144
    parser = StreamParser(
        tiny_config(
            header=header.hex(),
            trailer=trailer.hex(),
            mode="delimiter",
            max_length=max(8, len(header) + len(trailer)),
            max_buffer=size * 2,
        )
    )
    assert parser.feed(b"A" * size) == []
    assert parser.delimiter_bytes_scanned <= size * 3
    assert len(parser.buffer) < parser.config.max_length


def test_feed_output_budget_rolls_back_and_iterator_returns_every_frame(monkeypatch):
    parser = StreamParser(tiny_config(fields=[FrameField("value", 0, 1)]))
    monkeypatch.setattr(protocol, "MAX_RESULT_FIELDS", 3)
    parser.buffer.extend(b"z")
    before = (bytes(parser.buffer), parser.stream_offset, parser.discarded, parser.invalid_frames)
    with pytest.raises(ProtocolResourceError, match="input was not consumed"):
        parser.feed(b"abcd")
    assert (
        bytes(parser.buffer),
        parser.stream_offset,
        parser.discarded,
        parser.invalid_frames,
    ) == before
    frames = list(parser.iter_feed(b"abcd"))
    assert b"".join(frame.raw for frame in frames) == b"zabcd"


@pytest.mark.parametrize("budget", ["MAX_RESULT_FRAMES", "MAX_RESULT_TEXT_BYTES"])
def test_each_materialized_result_budget_is_enforced(monkeypatch, budget):
    parser = StreamParser(tiny_config())
    monkeypatch.setattr(protocol, budget, 1)
    with pytest.raises(ProtocolResourceError, match="result budget"):
        parser.feed(b"ab")
    assert parser.stream_offset == 0
    assert not parser.buffer


def test_feed_input_budget_and_bytes_like_validation(monkeypatch):
    parser = StreamParser(tiny_config())
    monkeypatch.setattr(protocol, "MAX_FEED_BYTES", 1)
    with pytest.raises(ProtocolResourceError, match="input exceeds"):
        parser.feed(b"ab")
    for method in (parser.feed, lambda value: list(parser.iter_feed(value))):
        with pytest.raises(ValueError, match="bytes-like"):
            method("abc")
    with pytest.raises(ValueError, match="contiguous"):
        list(parser.iter_feed(memoryview(b"abcdef")[::2]))
    assert parser.feed(memoryview(b"x"))[0].raw == b"x"


def test_iterator_cancellation_reentrancy_and_work_budget():
    parser = StreamParser(tiny_config())
    cancel = Event()
    cancel.set()
    with pytest.raises(CancelledError):
        list(parser.iter_feed(b"a", cancel=cancel))
    with pytest.raises(CancelledError):
        modbus_crc(b"a", cancel=cancel)
    iterator = parser.iter_feed(b"abc")
    assert next(iterator).raw == b"a"
    with pytest.raises(ValueError, match="already active"):
        list(parser.iter_feed(b"x"))
    iterator.close()
    assert b"".join(item.raw for item in parser.feed(b"")) == b"bc"
    with pytest.raises(ProtocolResourceError, match="work budget"):
        list(parser.iter_feed(b"ab", max_work_bytes=1))
    for limit in (True, 0, 1.0):
        with pytest.raises(ValueError, match="max_work_bytes"):
            list(StreamParser(tiny_config()).iter_feed(b"a", max_work_bytes=limit))


def test_parser_uses_a_configuration_snapshot():
    original = tiny_config()
    parser = StreamParser(original)
    original.fixed_length = 0
    original.fields.append(FrameField("bad", 0, 100))
    assert parser.feed(b"x")[0].fields == []


def test_delimiter_result_failure_restores_partial_header_and_search_state(monkeypatch):
    parser = StreamParser(tiny_config(header="ABCD", trailer="0A", mode="delimiter"))
    assert parser.feed(b"\xab") == []
    monkeypatch.setattr(protocol, "MAX_RESULT_FRAMES", 1)
    remainder = b"\xcdx\n\xab\xcdy\n"
    with pytest.raises(ProtocolResourceError):
        parser.feed(remainder)
    assert parser.buffer == b"\xab"
    assert parser.stream_offset == 0
    assert [frame.raw for frame in parser.iter_feed(remainder)] == [b"\xab\xcdx\n", b"\xab\xcdy\n"]


def test_extremely_long_repeated_header_noise_obeys_work_budget():
    parser = StreamParser(
        tiny_config(
            header="41" * 4096, trailer="0A", mode="delimiter", max_length=4097, max_buffer=8194
        )
    )
    with pytest.raises(ProtocolResourceError, match="work budget"):
        list(parser.iter_feed(b"A" * 10000, max_work_bytes=16384))
