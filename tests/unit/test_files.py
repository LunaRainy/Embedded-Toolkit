import pytest

from embedded_toolkit.core.files import atomic_output, check_range, parse_hex


def test_atomic_commit_and_overwrite(tmp_path):
    path = tmp_path / "file.bin"
    with atomic_output(path) as stream:
        stream.write(b"original")
    with pytest.raises(FileExistsError), atomic_output(path):
        pass
    with pytest.raises(RuntimeError), atomic_output(path, overwrite=True) as stream:
        stream.write(b"partial")
        raise RuntimeError("failed")
    assert path.read_bytes() == b"original"
    with atomic_output(path, overwrite=True) as stream:
        stream.write(b"replacement")
    assert path.read_bytes() == b"replacement"
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_concurrent_creation(tmp_path):
    path = tmp_path / "race.bin"
    with pytest.raises(FileExistsError), atomic_output(path) as stream:
        stream.write(b"new")
        path.write_bytes(b"other writer")
    assert path.read_bytes() == b"other writer"


def test_ranges_and_hex():
    assert check_range(10, 3) == (3, 7)
    assert check_range(10, 10, 0) == (10, 0)
    for offset, length in [(-1, 2), (0, -1), (11, 0), (8, 3)]:
        with pytest.raises(ValueError, match="exceeds"):
            check_range(10, offset, length)
    assert parse_hex("01 ff\n20") == b"\x01\xff "
    with pytest.raises(ValueError, match="Invalid HEX"):
        parse_hex("0G")
