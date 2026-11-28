import hashlib

from embedded_toolkit.core.binary import BinaryEditor, compare_files
from embedded_toolkit.core.firmware import FirmwareImage, export_binary, export_hex
from embedded_toolkit.core.flash import FlashLayout, Partition, merge_image


def test_bin_hex_edit_partition_merge_and_compare(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(bytes(range(256)))
    export_hex(FirmwareImage.open(source, 0x8000), tmp_path / "source.hex")
    export_binary(FirmwareImage.open(tmp_path / "source.hex"), tmp_path / "decoded.bin")
    assert compare_files(source, tmp_path / "decoded.bin").same == 256
    editor = BinaryEditor(tmp_path / "decoded.bin")
    editor.edit(4, b"TEST")
    editor.save_as(tmp_path / "edited.bin")
    layout = FlashLayout(
        0x8000,
        512,
        256,
        [Partition("app", 0x8100, 256, 256, firmware=str(tmp_path / "edited.bin"))],
    )
    report = merge_image(layout, tmp_path / "flash.bin")
    data = (tmp_path / "flash.bin").read_bytes()
    assert data[:256] == b"\xff" * 256
    assert data[260:264] == b"TEST"
    assert report["hashes"]["sha256"] == hashlib.sha256(data).hexdigest()
