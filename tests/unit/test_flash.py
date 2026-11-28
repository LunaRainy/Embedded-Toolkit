import hashlib
import json
from threading import Event

import pytest

from embedded_toolkit.core.files import CancelledError
from embedded_toolkit.core.flash import FlashLayout, Partition, merge_image


@pytest.fixture
def layout(tmp_path):
    boot, app = tmp_path / "boot.bin", tmp_path / "app.bin"
    boot.write_bytes(b"BOOT")
    app.write_bytes(b"APPLICATION")
    return FlashLayout(
        0x1000,
        64,
        4,
        [
            Partition("boot", 0x1000, 16, 4, firmware=str(boot)),
            Partition("app", 0x1020, 16, 4, firmware=str(app), fill=0),
        ],
    )


def test_merge_readback_hashes_and_gaps(layout, tmp_path):
    assert layout.validate() == [(0x1010, 0x1020), (0x1030, 0x1040)]
    progress = []
    report = merge_image(layout, tmp_path / "image.bin", progress=progress.append)
    expected = b"BOOT" + b"\xff" * 28 + b"APPLICATION" + bytes(5) + b"\xff" * 16
    assert (tmp_path / "image.bin").read_bytes() == expected
    assert report["hashes"]["sha256"] == hashlib.sha256(expected).hexdigest()
    assert report["verified"]
    assert report["start"] == 0x1000
    assert progress[-1] == 100
    restored = FlashLayout.from_json(layout.to_json())
    assert restored == layout


@pytest.mark.parametrize(
    "field,value",
    [
        ("base", -1),
        ("base", 1 << 64),
        ("size", 0),
        ("alignment", 0),
        ("alignment", 3),
        ("version", 99),
    ],
)
def test_layout_invalid(layout, field, value):
    setattr(layout, field, value)
    with pytest.raises(ValueError):
        layout.validate()


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", ""),
        ("name", "app"),
        ("start", 0x0),
        ("start", 0x1001),
        ("size", 65),
        ("alignment", 0),
        ("alignment", 3),
        ("fill", 256),
        ("size", 0),
    ],
)
def test_partition_invalid(layout, field, value):
    setattr(layout.partitions[0], field, value)
    with pytest.raises(ValueError):
        layout.validate()


def test_partition_overlap_firmware_size_and_missing_file(layout):
    layout.partitions[1].start = 0x100C
    with pytest.raises(ValueError, match="overlap"):
        layout.validate()
    layout.partitions[1].start = 0x1020
    layout.partitions[1].size = 4
    with pytest.raises(ValueError, match="firmware"):
        layout.validate()
    layout.partitions[1].firmware += ".missing"
    with pytest.raises(FileNotFoundError):
        layout.validate()


@pytest.mark.parametrize("kind", range(4))
def test_examples(kind):
    layout = FlashLayout.example(kind)
    assert layout.validate() == []
    assert len(layout.partitions) in (2, 3, 5)


def test_bad_examples_and_json():
    for kwargs in (dict(kind=4), dict(size=1), dict(alignment=0)):
        with pytest.raises(ValueError):
            FlashLayout.example(**kwargs)
    for text in (
        "[]",
        "{}",
        '{"partitions":0}',
        "x" * (4 * 1024 * 1024 + 1),
        json.dumps({"partitions": [{}] * 4097}),
    ):
        with pytest.raises(ValueError):
            FlashLayout.from_json(text)


def test_merge_limits_and_source_protection(layout, tmp_path):
    with pytest.raises(ValueError, match="limit"):
        merge_image(layout, tmp_path / "out.bin", max_size=1)
    with pytest.raises(ValueError, match="Fill"):
        merge_image(layout, tmp_path / "out.bin", fill=-1)
    with pytest.raises(ValueError, match="source"):
        merge_image(layout, layout.partitions[0].firmware, overwrite=True)
    cancel = Event()
    cancel.set()
    with pytest.raises(CancelledError):
        merge_image(layout, tmp_path / "out.bin", cancel=cancel)
    assert not (tmp_path / "out.bin").exists()


def test_cancel_during_hashing_preserves_previous_output(layout, tmp_path):
    destination = tmp_path / "existing.bin"
    destination.write_bytes(b"previous")
    cancel = Event()

    def progress(value):
        if value > 40:
            cancel.set()

    with pytest.raises(CancelledError):
        merge_image(layout, destination, overwrite=True, progress=progress, cancel=cancel)
    assert destination.read_bytes() == b"previous"


def test_empty_layout_and_fill(tmp_path):
    layout = FlashLayout(0, 8)
    assert layout.validate() == [(0, 8)]
    merge_image(layout, tmp_path / "fill.bin", fill=0x55)
    assert (tmp_path / "fill.bin").read_bytes() == b"\x55" * 8
