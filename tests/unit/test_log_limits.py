import pytest

from embedded_toolkit.core.logs import (
    MAX_REGEX_CHARS,
    LogQuery,
    detect_encoding_sample,
    parse_level,
    scan_logs,
)


@pytest.mark.parametrize("field", ["pattern", "timestamp_pattern", "level_pattern"])
@pytest.mark.parametrize("value", ["x" * (MAX_REGEX_CHARS + 1), 42])
def test_regex_configuration_size_and_type_limits(field, value):
    with pytest.raises(ValueError, match=field):
        LogQuery(**{field: value}).validate()


def test_unknown_custom_levels_do_not_grow_counter_keys(tmp_path):
    path = tmp_path / "levels.log"
    path.write_text("\n".join(f"custom_{i} event" for i in range(10000)), encoding="utf-8")
    query = LogQuery(level_pattern=r"^(\S+)")
    summary = scan_logs(path, query, preview_limit=0)
    assert summary.levels == {"UNKNOWN": 10000}
    assert parse_level("warning", LogQuery(level_pattern="warning")) == "WARN"


@pytest.mark.parametrize("field", ["pattern", "timestamp_pattern", "level_pattern"])
def test_regex_timeout_reports_precise_record_offset(tmp_path, field):
    path = tmp_path / "bad.log"
    path.write_bytes(("INFO harmless\n" + "a" * 50000 + "!\n").encode("utf-8"))
    destination = tmp_path / "existing.log"
    destination.write_bytes(b"preserve")
    with pytest.raises(TimeoutError, match="record byte offset 0xE"):
        scan_logs(
            path,
            LogQuery(**{field: "(a+)+$"}, regex_timeout=0.001),
            output=destination,
            overwrite=True,
        )
    assert destination.read_bytes() == b"preserve"


def test_regex_parser_recursion_is_actionable(monkeypatch):
    from embedded_toolkit.core import logs

    def fail(_expression):
        raise RecursionError("nested")

    monkeypatch.setattr(logs.regex, "compile", fail)
    with pytest.raises(ValueError, match="pattern.*nesting"):
        LogQuery(pattern="nested").validate()


def test_retained_stream_encoding_sample_is_bounded():
    assert detect_encoding_sample(b"\xff\xfe" + "test\n".encode("utf-16-le")) == "utf-16-le"
    # A valid UTF-8 prefix stays valid when sampling splits a final multibyte character.
    assert detect_encoding_sample(b"a" * 65535 + "🙂".encode()) == "utf-8"
