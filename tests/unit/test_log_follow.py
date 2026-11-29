import os
from threading import Event

import pytest

from embedded_toolkit.core.files import CancelledError
from embedded_toolkit.core.log_follow import LogFollower, file_identity
from embedded_toolkit.core.logs import LogQuery, iter_records


def append(path, data):
    with path.open("ab") as stream:
        stream.write(data)


def texts(batch):
    return [record.text for record in batch.records]


def drain(follower, *, count=10, **kwargs):
    output = []
    for _ in range(count):
        batch = follower.poll(**kwargs)
        output.extend(batch.records)
    return output


def test_append_partial_utf8_without_missing_or_duplicate_lines(tmp_path):
    path = tmp_path / "app.log"
    path.write_bytes(b"2026-11-29 10:00:00 INFO first\npart")
    with LogFollower(path) as follower:
        initial = follower.poll()
        assert texts(initial) == ["2026-11-29 10:00:00 INFO first"]
        assert initial.records[0].level == "INFO"
        assert initial.records[0].timestamp.year == 2026
        assert initial.offset == 31
        assert initial.pending_bytes == 4
        assert not follower.poll().records
        append(path, b"ial " + "中文".encode()[:2])
        assert not follower.poll().records
        append(path, "中文".encode()[2:] + b"\nlast\n")
        batch = follower.poll()
        assert texts(batch) == ["partial 中文", "last"]
        assert batch.pending_bytes == 0
        assert batch.offset == path.stat().st_size
        assert not follower.poll().records


@pytest.mark.parametrize(
    "encoding", ["utf-8-sig", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]
)
def test_multibyte_code_units_and_split_delimiters(tmp_path, encoding):
    path = tmp_path / "app.log"
    text = "INFO one\n错误中文\n"
    path.write_bytes(text.encode(encoding))
    with LogFollower(path, encoding) as follower:
        records = drain(follower, count=path.stat().st_size + 2, max_bytes=1)
        expected = list(iter_records(path, encoding))
        assert records == expected
        assert follower.pending_bytes == 0


def test_bom_implicit_endianness(tmp_path):
    path = tmp_path / "app.log"
    path.write_text("INFO first\nWARN second\n", encoding="utf-16")
    with LogFollower(path, "utf-16") as follower:
        assert texts(follower.poll()) == ["INFO first", "WARN second"]


def test_auto_encoding_per_generation_and_missing_path_gap(tmp_path):
    path = tmp_path / "app.log"
    path.write_text("INFO UTF8 中文\n", encoding="utf-8")
    with LogFollower(path, "auto") as follower:
        assert texts(follower.poll()) == ["INFO UTF8 中文"]
        path.rename(tmp_path / "old.log")
        assert not follower.poll().records
        path.write_text("WARN UTF16 中文\n", encoding="utf-16")
        assert texts(follower.poll()) == ["WARN UTF16 中文"]
        assert follower.encoding.startswith("utf-16-")


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "utf-32"])
def test_auto_encoding_empty_file_then_bytewise_bom(tmp_path, encoding):
    path = tmp_path / "app.log"
    path.write_bytes(b"")
    data = "INFO 中文\n".encode(encoding)
    with LogFollower(path, "auto") as follower:
        assert follower.poll().records == []
        records = []
        for byte in data:
            append(path, bytes([byte]))
            records.extend(follower.poll().records)
        assert [record.text for record in records] == ["INFO 中文"]
        assert follower.pending_bytes == 0


def test_rotation_drains_renamed_descriptor_then_new_file(tmp_path):
    path, rotated = tmp_path / "app.log", tmp_path / "app.log.1"
    path.write_bytes(b"first\n")
    with LogFollower(path) as follower:
        assert texts(follower.poll()) == ["first"]
        path.rename(rotated)
        append(rotated, b"last old\nold partial")
        missing = follower.poll()
        assert texts(missing) == ["last old"]
        assert "temporarily missing" in missing.events[0]
        path.write_bytes(b"new first\nnew second\n")
        batch = follower.poll()
        assert texts(batch) == ["old partial"]
        assert batch.records[0].complete is False
        assert any("rotated" in event for event in batch.events)
        assert texts(follower.poll()) == ["new first", "new second"]
        assert not follower.poll().records


def test_same_size_atomic_replacement_and_identity(tmp_path):
    path, replacement = tmp_path / "app.log", tmp_path / "replacement.log"
    path.write_bytes(b"old line\n")
    original = file_identity(path.stat())
    with LogFollower(path) as follower:
        assert texts(follower.poll()) == ["old line"]
        replacement.write_bytes(b"new line\n")
        if os.name == "nt":
            # MoveFileEx (os.replace) cannot replace an open target on Windows.
            # ReplaceFileW is Windows' API for replacing a shared open file.
            import ctypes

            replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
            replace.argtypes = [
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            replace.restype = ctypes.c_int
            assert replace(str(path), str(replacement), None, 0, None, None)
        else:
            os.replace(replacement, path)
        assert file_identity(path.stat()) != original
        assert texts(follower.poll()) == ["new line"]
        assert not follower.poll().records


def test_truncation_and_copytruncate_regrow(tmp_path):
    path = tmp_path / "app.log"
    path.write_bytes(b"old first\nold second\n")
    with LogFollower(path) as follower:
        assert len(follower.poll().records) == 2
        path.write_bytes(b"short\n")
        batch = follower.poll()
        assert texts(batch) == ["short"]
        assert any("truncated" in event for event in batch.events)
        # Truncate and regrow past the old cursor between polls: changed anchors
        # identify this generation even though a size-only check cannot.
        path.write_bytes(b"replacement line one\nreplacement line two\n")
        batch = follower.poll()
        assert texts(batch) == ["replacement line one", "replacement line two"]
        assert any("rewritten" in event for event in batch.events)


def test_read_ahead_old_records_survive_truncation(tmp_path):
    path = tmp_path / "app.log"
    path.write_bytes(b"one\ntwo\nthree\npartial")
    with LogFollower(path) as follower:
        assert texts(follower.poll(limit=1)) == ["one"]
        path.write_bytes(b"new\n")
        records = drain(follower, limit=1)
        assert [record.text for record in records] == ["two", "three", "partial", "new"]
        assert records[2].complete is False


def test_initial_offset_and_waiting_missing_path(tmp_path):
    path = tmp_path / "later.log"
    with LogFollower(path) as follower:
        assert "waiting" in follower.poll().events[0]
        path.write_bytes(b"old\nnew\n")
        assert texts(follower.poll()) == ["old", "new"]
    with LogFollower(path, offset=4) as follower:
        assert texts(follower.poll()) == ["new"]
        assert follower.offset == 8
    with LogFollower(path, offset=100) as follower, pytest.raises(ValueError, match="outside"):
        follower.poll()


def test_long_record_budget_offsets_and_preview(tmp_path):
    path = tmp_path / "long.log"
    path.write_bytes(b"a" * 200000 + b"\nnext\n")
    with LogFollower(path, max_line_bytes=32) as follower:
        assert not follower.poll(max_bytes=50000).records
        assert follower.pending_bytes == 50000
        records = drain(follower, max_bytes=50000)
        assert records[0].text == "a" * 32
        assert records[0].truncated
        assert records[0].end == 200001
        assert records[1].text == "next"


def test_cancelled_poll_retains_completed_records(tmp_path, monkeypatch):
    path = tmp_path / "app.log"
    path.write_bytes(b"one\ntwo\n")
    event = Event()
    with LogFollower(path) as follower:
        event.set()
        with pytest.raises(CancelledError):
            follower.poll(cancel=event)
        event.clear()
        original = follower._consume

        def cancel_after_consumption(limit):
            original(limit)
            if follower._ready:
                event.set()

        monkeypatch.setattr(follower, "_consume", cancel_after_consumption)
        with pytest.raises(CancelledError):
            follower.poll(cancel=event)
        event.clear()
        monkeypatch.setattr(follower, "_consume", original)
        assert texts(follower.poll(cancel=event)) == ["one", "two"]
        assert not follower.poll().records


def test_metadata_timeout_preserves_record_and_reports_offset(tmp_path, monkeypatch):
    import embedded_toolkit.core.log_follow as module

    path = tmp_path / "app.log"
    path.write_bytes(b"one\n")
    monkeypatch.setattr(
        module, "parse_level", lambda *_: (_ for _ in ()).throw(TimeoutError("deadline"))
    )
    with LogFollower(path) as follower:
        batch = follower.poll()
        assert texts(batch) == ["one"]
        assert batch.records[0].level == "UNKNOWN"
        assert "offset 0x0" in batch.events[0]


def test_rotation_finalizes_dangling_code_unit_once(tmp_path):
    path = tmp_path / "app.log"
    path.write_bytes("old".encode("utf-16-le") + b"\xff")
    with LogFollower(path, "utf-16-le") as follower:
        assert follower.poll().pending_bytes == 7
        path.rename(tmp_path / "old.log")
        path.write_bytes("new\n".encode("utf-16-le"))
        old = follower.poll()
        assert texts(old) == ["old\ufffd"]
        assert old.records[0].complete is False
        assert old.records[0].end == 7
        assert texts(follower.poll()) == ["new"]
        assert not follower.poll().records


def test_custom_metadata_matches_core_iterator(tmp_path):
    path = tmp_path / "app.log"
    path.write_text("[29/11/2026 12:34:56] E: issue\n", encoding="utf-8")
    query = LogQuery(
        timestamp_pattern=r"\[(.*?)\]",
        timestamp_format="%d/%m/%Y %H:%M:%S",
        level_pattern=r"\] ([A-Z]):",
        level_aliases={"E": "ERROR"},
    )
    with LogFollower(path, query=query) as follower:
        assert follower.poll().records == list(iter_records(path, query=query))


def test_file_identity_fallback_for_filesystems_without_inode():
    from types import SimpleNamespace

    assert file_identity(SimpleNamespace(st_dev=1, st_ino=0, st_birthtime_ns=7, st_ctime_ns=9)) == (
        1,
        0,
        7,
    )
    assert file_identity(SimpleNamespace(st_dev=1, st_ino=0, st_ctime_ns=9)) == (1, 0, 9)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_line_bytes": 0},
        {"max_line_bytes": 16777217},
        {"offset": -1},
        {"encoding": "unknown-encoding"},
    ],
)
def test_invalid_construction(tmp_path, kwargs):
    with pytest.raises((ValueError, LookupError)):
        LogFollower(tmp_path / "app.log", **kwargs)


def test_invalid_poll_and_closed_follower(tmp_path):
    path = tmp_path / "app.log"
    path.write_bytes(b"a\n")
    follower = LogFollower(path)
    for kwargs in ({"limit": 0}, {"limit": 10001}, {"max_bytes": 0}, {"max_bytes": 16777217}):
        with pytest.raises(ValueError):
            follower.poll(**kwargs)
    follower.close()
    with pytest.raises(RuntimeError, match="closed"):
        follower.poll()
    with LogFollower(path, "utf-16-le", offset=1) as follower:
        with pytest.raises(ValueError, match="aligned"):
            follower.poll()
    with LogFollower(path, "cp037") as follower:
        with pytest.raises(ValueError, match="newline"):
            follower.poll()
