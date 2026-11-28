import json
from contextlib import contextmanager
from threading import Event

import pytest

from embedded_toolkit.core import binary
from embedded_toolkit.core.binary import BinaryEditor, compare_files
from embedded_toolkit.core.files import CancelledError


@pytest.fixture
def files(tmp_path):
    left, right = tmp_path / "left.bin", tmp_path / "right.bin"
    left.write_bytes(b"ABCDEF")
    right.write_bytes(b"ABxDEyZ")
    return left, right


def test_paged_edit_undo_save(files, tmp_path):
    left, _ = files
    document = BinaryEditor(left, 0x8000000)
    assert "0000000008000000" in document.page()
    document.edit(2, b"12")
    assert document.read(0, 6) == b"AB12EF"
    assert document.undo()
    assert document.read(0, 6) == b"ABCDEF"
    assert not document.undo()
    assert document.redo()
    assert not document.redo()
    document.fill(0, 2, 0xFF)
    assert not document.redo()
    document.save_as(tmp_path / "out.bin")
    assert (tmp_path / "out.bin").read_bytes() == b"\xff\xff12EF"
    assert left.read_bytes() == b"ABCDEF"
    document.export_range(tmp_path / "part.bin", 1, 3)
    assert (tmp_path / "part.bin").read_bytes() == b"\xff12"


@pytest.mark.parametrize("args", [(-1, 1), (7, 0), (0, 7)])
def test_ranges(files, args):
    with pytest.raises(ValueError):
        BinaryEditor(files[0]).read(*args)


def test_editor_validation_and_truncation(files, tmp_path, monkeypatch):
    path, _ = files
    document = BinaryEditor(path)
    for width in (0, 10, 64):
        with pytest.raises(ValueError):
            document.page(width=width)
    with pytest.raises(ValueError):
        document.page(rows=0)
    with pytest.raises(ValueError):
        document.fill(0, 1, 256)
    with pytest.raises(ValueError, match="Source overwrite"):
        document.save_as(path, overwrite=True)
    with pytest.raises(ValueError):
        BinaryEditor(path, -1)
    monkeypatch.setattr(binary, "MAX_EDIT", 2)
    with pytest.raises(ValueError, match="page"):
        document.read(0, 3)
    with pytest.raises(ValueError, match="budget"):
        document.edit(0, b"123")
    with pytest.raises(ValueError, match="fill operation"):
        document.fill(0, 3, 0)
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="truncated"):
        document.read(0, 1)


def test_edit_budgets_and_sparse_read(files, monkeypatch):
    document = BinaryEditor(files[0])
    document.edit(1, b"x")
    assert document.read(0, 6) == b"AxCDEF"
    monkeypatch.setattr(binary, "MAX_EDIT", 2)
    document.edit(1, b"y")
    document.edit(1, b"z")
    assert document.undo_evicted == 1
    assert document.read(1, 1) == b"z"


def test_search_chunk_overlap_and_edited_bytes(files, monkeypatch):
    document = BinaryEditor(files[0])
    monkeypatch.setattr(binary, "CHUNK", 4)
    assert document.search(b"DE") == [3]
    document.edit(0, b"AA")
    assert document.search(b"A", max_results=1) == [0]
    assert document.search(b"A") == [0, 1]
    assert document.search(b"A", start=2) == []
    for pattern in (b"", b"abcde"):
        with pytest.raises(ValueError):
            document.search(pattern)
    with pytest.raises(ValueError):
        document.search(b"A", max_results=0)


def test_compare_reports_and_exports(files, tmp_path):
    report = compare_files(*files)
    assert (report.same, report.different, report.right_only, report.left_only) == (4, 2, 1, 0)
    assert report.first_difference == 2
    assert report.last_difference == 6
    assert [(r.start, r.end, r.kind) for r in report.intervals] == [
        (2, 3, "different"),
        (5, 6, "different"),
        (6, 7, "right_only"),
    ]
    assert report.difference_ratio == pytest.approx(3 / 7)
    for suffix in ("json", "csv", "txt"):
        report.export(tmp_path / f"report.{suffix}")
        assert (tmp_path / f"report.{suffix}").stat().st_size > 0
    assert json.loads((tmp_path / "report.json").read_text())["size_difference"] == 1
    reverse = compare_files(files[1], files[0])
    assert reverse.left_only == 1


def test_compare_address_ignore_and_caps(files):
    report = compare_files(
        *files, mode="address", left_base=0x100, right_base=0x103, ignore_ranges=[(0x104, 0x105)]
    )
    assert report.left_only == 3
    assert report.right_only == 4
    assert report.ignored == 1
    assert report.different == 2
    report = compare_files(*files, max_intervals=1)
    assert report.intervals_truncated
    assert len(report.intervals) == 1
    report = compare_files(*files, mode="address", left_base=0x100, right_base=0x1000)
    assert (report.left_only, report.right_only) == (6, 7)
    report = compare_files(files[0], files[0])
    assert report.same == 6
    assert report.first_difference is None


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(mode="bad"),
        dict(mode="address", left_base=-1),
        dict(ignore_ranges=[(1, 1)]),
        dict(max_intervals=0),
    ],
)
def test_compare_invalid(files, kwargs):
    with pytest.raises(ValueError):
        compare_files(*files, **kwargs)


def test_empty_comparison_and_cancellation(files, tmp_path):
    empty = tmp_path / "empty"
    empty.touch()
    assert compare_files(empty, empty).difference_ratio == 0
    cancel = Event()
    cancel.set()
    with pytest.raises(CancelledError):
        compare_files(*files, cancel=cancel)
    document = BinaryEditor(files[0])
    with pytest.raises(CancelledError):
        document.search(b"A", cancel=cancel)
    with pytest.raises(CancelledError):
        document.save_as(tmp_path / "cancel.bin", cancel=cancel)
    assert not (tmp_path / "cancel.bin").exists()


def test_continuous_difference_runs(files, monkeypatch):
    files[0].write_bytes(b"AAAAAA")
    files[1].write_bytes(b"BBBBBB")
    monkeypatch.setattr(binary, "CHUNK", 2)
    progress = []
    report = compare_files(*files, progress=progress.append)
    assert len(report.intervals) == 1
    assert report.intervals[0].end == 6
    assert progress[-1] == 100


def test_confirmed_source_replacement_retains_unique_backups(files):
    source, _ = files
    document = BinaryEditor(source)
    document.edit(1, b"test")
    with pytest.raises(PermissionError, match="confirmation"):
        document.save_in_place()
    assert source.read_bytes() == b"ABCDEF"
    backup = document.save_in_place(confirmed=True)
    assert source.read_bytes() == b"AtestF"
    assert document.read(0, 6) == b"AtestF"
    assert not document.history
    assert not document.changes
    assert source.with_name(source.name + ".bak").read_bytes() == b"ABCDEF"
    assert backup == str(source.with_name(source.name + ".bak"))
    document.edit(0, b"2")
    next_backup = document.save_in_place(confirmed=True)
    assert next_backup.endswith(".bak.1")
    assert source.with_name(source.name + ".bak").read_bytes() == b"ABCDEF"
    assert source.with_name(source.name + ".bak.1").read_bytes() == b"AtestF"


def test_source_replacement_can_explicitly_disable_backup(files):
    source, _ = files
    document = BinaryEditor(source)
    document.edit(0, b"x")
    assert document.save_in_place(confirmed=True, backup=False) is None
    assert source.read_bytes() == b"xBCDEF"
    assert not source.with_name(source.name + ".bak").exists()


@pytest.mark.parametrize("cancel_at", [0, 20, 60, 100])
def test_source_replacement_cancellation_keeps_original(files, cancel_at):
    source, _ = files
    document = BinaryEditor(source)
    document.edit(0, b"CHANG")
    cancel = Event()
    if cancel_at == 0:
        cancel.set()

    def progress(value):
        if value >= cancel_at:
            cancel.set()

    with pytest.raises(CancelledError):
        document.save_in_place(confirmed=True, progress=progress, cancel=cancel)
    assert source.read_bytes() == b"ABCDEF"


@pytest.mark.parametrize("failure", ["write", "readback"])
def test_source_replacement_io_or_verification_failure_is_atomic(files, monkeypatch, failure):
    source, _ = files
    original_atomic_output = binary.atomic_output

    class FaultyOutput:
        def __init__(self, stream):
            self.stream = stream

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def write(self, block):
            if failure == "write":
                raise OSError("injected disk failure")
            return self.stream.write(block)

        def read(self, length):
            self.stream.read(length)
            return bytes(length)

    @contextmanager
    def faulty_atomic_output(path, **kwargs):
        with original_atomic_output(path, **kwargs) as output:
            yield FaultyOutput(output) if path == source else output

    monkeypatch.setattr(binary, "atomic_output", faulty_atomic_output)
    document = BinaryEditor(source)
    document.edit(1, b"xx")
    with pytest.raises((OSError, ValueError), match="failure|readback"):
        document.save_in_place(confirmed=True)
    assert source.read_bytes() == b"ABCDEF"
    assert source.with_name(source.name + ".bak").read_bytes() == b"ABCDEF"
