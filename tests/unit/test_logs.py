import datetime as dt
import threading

import pytest
import regex

from embedded_toolkit.core.files import CancelledError
from embedded_toolkit.core.logs import (
    LogQuery,
    detect_encoding,
    iter_records,
    parse_level,
    parse_timestamp,
    read_page,
    scan_logs,
    timestamp_delta,
)


@pytest.fixture
def logfile(tmp_path):
    path = tmp_path / "test.log"
    path.write_text(
        "2026-11-29 10:00:00.100 INFO start\n"
        "2026-11-29 10:00:01.200 ERROR uart timeout 1\n"
        "2026-11-29 10:00:02,100 WARN uart slow\n"
        "unparsed ERROR retain me\n"
        "repeat\nrepeat\n",
        encoding="utf-8",
    )
    return path


def test_paging_offsets_encoding_delta(logfile):
    assert detect_encoding(logfile) == "utf-8"
    first, offset = read_page(logfile, limit=2)
    assert len(first) == 2
    assert first[1].level == "ERROR"
    assert timestamp_delta(*first) == 1.1
    second, end = read_page(logfile, offset, limit=10)
    assert len(second) == 4
    assert end == logfile.stat().st_size
    assert read_page(logfile, end) == ([], end)
    assert first[0].timestamp == dt.datetime(2026, 11, 29, 10, 0, 0, 100000)
    with pytest.raises(ValueError, match="timestamp"):
        timestamp_delta(first[0], second[-1])


def test_filters_stats_and_preserving_unknown(logfile, tmp_path):
    output = tmp_path / "filtered.log"
    summary = scan_logs(
        logfile,
        LogQuery(
            start=dt.datetime(2026, 11, 29, 10, 0, 2), keywords=("uart", "retain"), operator="OR"
        ),
        output=output,
    )
    assert summary.total == 6
    assert summary.matched == 2
    assert summary.levels["ERROR"] == 2
    assert summary.unparsed_timestamps == 3
    assert summary.repeats == [("repeat", 2)]
    assert "WARN uart slow" in output.read_text()
    assert "unparsed ERROR retain me" in output.read_text()
    summary = scan_logs(
        logfile,
        LogQuery(keywords=("uart", "timeout"), operator="AND", pattern="ERROR", levels=("ERROR",)),
    )
    assert summary.matched == 1
    summary = scan_logs(logfile, LogQuery(end=dt.datetime(2026, 11, 29, 9)), preview_limit=0)
    assert summary.matched == 3
    assert summary.preview == []


def test_custom_timestamp_and_failed_parse():
    query = LogQuery(timestamp_pattern=r"\[(.*?)\]", timestamp_format="%H:%M:%S")
    assert parse_timestamp("[12:01:03] text", query).hour == 12
    assert parse_timestamp("[broken] text", query) is None
    assert parse_timestamp("no timestamp", query) is None
    assert parse_timestamp("2026-99-99 99:99:99") is None


def test_empty_bad_encoding_and_bom(tmp_path):
    path = tmp_path / "empty.log"
    path.write_bytes(b"")
    assert scan_logs(path, LogQuery()).total == 0
    path.write_bytes(b"\xef\xbb\xbfhello\n")
    assert detect_encoding(path) == "utf-8-sig"
    path.write_bytes("测试日志一条".encode("gb18030"))
    assert detect_encoding(path)
    path.write_bytes("INFO 测试\nERROR 下一行\n".encode("utf-16"))
    assert detect_encoding(path) == "utf-16-le"
    assert len(list(iter_records(path, "utf-16"))) == 2


@pytest.mark.parametrize(
    "query",
    [
        LogQuery(operator="X"),
        LogQuery(regex_timeout=0),
        LogQuery(regex_timeout=2),
        LogQuery(start=dt.datetime(2026, 2, 1), end=dt.datetime(2026, 1, 1)),
        LogQuery(pattern="["),
        LogQuery(timestamp_pattern="["),
    ],
)
def test_invalid_query(logfile, query):
    with pytest.raises((ValueError, regex.error)):
        scan_logs(logfile, query)


def test_bounds_cancel_atomic_failure(logfile, tmp_path):
    for offset in (-1, logfile.stat().st_size + 1):
        with pytest.raises(ValueError):
            list(iter_records(logfile, offset=offset))
    with pytest.raises(ValueError):
        list(iter_records(logfile, max_line_bytes=0))
    with pytest.raises(ValueError):
        read_page(logfile, limit=0)
    with pytest.raises(ValueError):
        scan_logs(logfile, LogQuery(), preview_limit=-1)
    with pytest.raises(ValueError, match="source"):
        scan_logs(logfile, LogQuery(), output=logfile, overwrite=True)
    event = threading.Event()
    event.set()
    output = tmp_path / "cancelled.log"
    with pytest.raises(CancelledError):
        scan_logs(logfile, LogQuery(), output=output, cancel=event)
    assert not output.exists()
    with pytest.raises(FileNotFoundError):
        scan_logs(tmp_path / "missing", LogQuery())


def test_long_line_bounded_preview_full_export(tmp_path):
    source = tmp_path / "long.log"
    content = b"ERROR " + b"x" * 600000 + b"\nINFO next\n"
    source.write_bytes(content)
    records = list(iter_records(source, max_line_bytes=128))
    assert len(records) == 2
    assert records[0].truncated
    assert len(records[0].text) == 128
    output = tmp_path / "long-export.log"
    summary = scan_logs(source, LogQuery(keywords=("ERROR",)), output=output)
    assert summary.truncated_lines == 1
    assert output.read_bytes() == content[: content.index(b"\n") + 1]


def test_regex_timeout_preserves_existing_output(tmp_path):
    source = tmp_path / "attack.log"
    source.write_text("a" * 50000 + "!\n")
    output = tmp_path / "old.log"
    output.write_bytes(b"existing")
    with pytest.raises(TimeoutError):
        scan_logs(
            source, LogQuery(pattern="(a+)+$", regex_timeout=0.001), output=output, overwrite=True
        )
    assert output.read_bytes() == b"existing"


def test_progress_and_scan_cancel(logfile):
    values = []
    scan_logs(logfile, LogQuery(), progress=values.append)
    assert values[-1] == 100


@pytest.mark.parametrize(
    "encoding", ["utf-8-sig", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]
)
def test_multibyte_line_boundaries_and_export(tmp_path, encoding):
    path = tmp_path / "encoded.log"
    text = "INFO 测试਀行\nERROR 下一行\n"
    path.write_bytes(text.encode(encoding))
    records = list(iter_records(path, encoding))
    assert [item.text for item in records] == text.splitlines()
    assert records[0].level == "INFO"
    assert records[-1].end == path.stat().st_size
    records2, offset = read_page(path, records[0].end, encoding=encoding)
    assert len(records2) == 1
    assert offset == path.stat().st_size
    if encoding.startswith(("utf-16", "utf-32")):
        with pytest.raises(ValueError, match="aligned"):
            list(iter_records(path, encoding, offset=1))


def test_encoding_sample_partial_utf8_and_unicode_boms(tmp_path):
    path = tmp_path / "sample.log"
    path.write_bytes(b"x" * 65535 + "测试".encode())
    assert detect_encoding(path) == "utf-8"
    assert read_page(path, encoding="utf-8")[0][0].text.endswith("测试")
    for encoding, bom in [
        ("utf-16-be", b"\xfe\xff"),
        ("utf-32-le", b"\xff\xfe\0\0"),
        ("utf-32-be", b"\0\0\xfe\xff"),
    ]:
        path.write_bytes(bom + "INFO a\n".encode(encoding))
        assert detect_encoding(path) == encoding
        assert read_page(path, encoding=encoding)[0][0].text == "INFO a"
    path.write_bytes(b"plain ASCII")
    with pytest.raises(ValueError, match="BOM"):
        list(iter_records(path, "utf-16"))


def test_cancel_during_single_huge_record(tmp_path):
    path = tmp_path / "giant.log"
    path.write_bytes(b"x" * 1000000)

    class CancelAfterRead:
        calls = 0

        def is_set(self):
            self.calls += 1
            return self.calls > 2

    with pytest.raises(CancelledError):
        read_page(path, cancel=CancelAfterRead())


def test_follow_waits_for_partial_record(tmp_path):
    path = tmp_path / "follow.log"
    path.write_bytes(b"INFO complete\nERROR partial")
    records, offset = read_page(path, complete_only=True)
    assert len(records) == 1
    assert offset == 14
    assert not read_page(path, offset)[0][0].complete
    assert read_page(path, offset, complete_only=True) == ([], offset)
    with path.open("ab") as output:
        output.write(b" continuation\n")
    records, end = read_page(path, offset, complete_only=True)
    assert records[0].text == "ERROR partial continuation"
    assert end == path.stat().st_size


def test_explicit_timezone_policy():
    for query in [
        LogQuery(start=dt.datetime(2026, 1, 1, tzinfo=dt.UTC)),
        LogQuery(timestamp_format="%H:%M:%S%z"),
    ]:
        with pytest.raises(ValueError, match="timezone"):
            query.validate()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-16-be"])
def test_full_record_keyword_search_crosses_chunks_and_casefolds(tmp_path, encoding):
    path = tmp_path / "full.log"
    unit = len("x".encode(encoding))
    prefix_characters = (65536 * 5) // unit - 3
    text = "INFO " + "x" * (prefix_characters - 5) + "StraßeNEEDLE" + "y" * 100000 + "tailend\n"
    path.write_bytes(text.encode(encoding))
    summary = scan_logs(path, LogQuery(keywords=("STRASSENEEDLE", "TAILEND")), encoding=encoding)
    assert summary.matched == 1
    assert summary.truncated_lines == 1
    summary = scan_logs(
        path, LogQuery(keywords=("missing", "needle"), operator="OR"), encoding=encoding
    )
    assert summary.matched == 1
    summary = scan_logs(
        path, LogQuery(keywords=("missing", "needle"), operator="AND"), encoding=encoding
    )
    assert summary.matched == 0


def test_truncated_record_hash_uses_full_suffix(tmp_path):
    path = tmp_path / "distinct.log"
    prefix = b"INFO " + b"x" * 300000
    path.write_bytes(prefix + b"first\n" + prefix + b"second\n" + prefix + b"first\n")
    summary = scan_logs(path, LogQuery())
    assert summary.total == 3
    assert len(summary.repeats) == 1
    assert summary.repeats[0][1] == 2


def test_regex_long_record_explicit_limit_atomic_output(tmp_path):
    path = tmp_path / "long.log"
    path.write_bytes(b"INFO first\n" + b"x" * 300000 + b"needle\n")
    output = tmp_path / "filtered.log"
    output.write_bytes(b"keep existing")
    with pytest.raises(ValueError, match="offset 0xB.*262144"):
        scan_logs(path, LogQuery(pattern="needle"), output=output, overwrite=True)
    assert output.read_bytes() == b"keep existing"


@pytest.mark.parametrize(
    "keywords", [("x",) * 129, ("x" * 4097,), tuple("x" * 1000 for _ in range(100)), (12,)]
)
def test_keyword_resource_bounds(keywords):
    with pytest.raises(ValueError, match="Keywords"):
        LogQuery(keywords=keywords).validate()


def test_custom_level_schema_aliases_and_timeout(tmp_path):
    path = tmp_path / "custom.log"
    path.write_text("[E] driver failure\n[W] retry\n[I] connected\nplain line\n")
    query = LogQuery(
        level_pattern=r"\[([EWI])\]", level_aliases={"E": "ERROR", "W": "WARN", "I": "INFO"}
    )
    summary = scan_logs(path, query)
    assert summary.levels == {"ERROR": 1, "WARN": 1, "INFO": 1, "UNKNOWN": 1}
    assert parse_level("E", LogQuery(level_pattern="E", level_aliases={"E": "ERROR"})) == "ERROR"
    for aliases in [[], {"E": "WRONG"}, {1: "ERROR"}, {"E": 12}]:
        with pytest.raises(ValueError, match="aliases"):
            LogQuery(level_aliases=aliases).validate()
    with pytest.raises(regex.error):
        LogQuery(level_pattern="[").validate()
    path.write_text("a" * 50000 + "!\n")
    with pytest.raises(TimeoutError):
        scan_logs(path, LogQuery(level_pattern="(a+)+$", regex_timeout=0.001))


def test_cancel_full_record_rescan(tmp_path, monkeypatch):
    from embedded_toolkit.core import logs

    path = tmp_path / "long.log"
    path.write_bytes(b"x" * 400000)
    event = threading.Event()
    original = logs._inspect_full_record

    def cancel_before_rescan(*args, **kwargs):
        event.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(logs, "_inspect_full_record", cancel_before_rescan)
    with pytest.raises(CancelledError, match="Long log"):
        scan_logs(path, LogQuery(keywords=("x",)), cancel=event)
