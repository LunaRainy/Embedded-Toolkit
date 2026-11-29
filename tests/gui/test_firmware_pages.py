import pytest

from embedded_toolkit.core.flash import FlashLayout
from embedded_toolkit.ui import firmware_pages
from embedded_toolkit.ui.firmware_pages import BinaryPage, FirmwarePage, FlashPage


@pytest.mark.parametrize("page_type", [BinaryPage, FirmwarePage, FlashPage])
def test_pages_start(qtbot, page_type):
    page = page_type()
    qtbot.addWidget(page)
    page.show()
    assert page.isVisible()


def test_firmware_open_analyze(qtbot, tmp_path):
    source = tmp_path / "test.bin"
    source.write_bytes(b"123456789")
    page = FirmwarePage()
    qtbot.addWidget(page)
    page.base.setText("0x8000000")
    page.load_file(str(source))
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.image is not None
    assert "CBF43926" in page.output.toPlainText()


def test_binary_edit_search_compare(qtbot, tmp_path):
    source = tmp_path / "test.bin"
    source.write_bytes(b"ABCDEFGH")
    page = BinaryPage()
    qtbot.addWidget(page)
    page.load_file(str(source))
    assert "41 42 43" in page.view.toPlainText()
    page.edit_offset.setText("0x2")
    page.edit_bytes.setText("01 02")
    page.edit()
    assert page.document.read(2, 2) == b"\1\2"
    page.history(False)
    assert page.document.read(2, 2) == b"CD"
    page.search_text.setText("43 44")
    page.search()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.offset.text() == "0x2"
    page.left_path.setText(str(source))
    page.right_path.setText(str(source))
    page.compare()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.report.same == 8


def test_flash_edit_validate_and_persist(qtbot):
    page = FlashPage()
    qtbot.addWidget(page)
    assert '"valid": true' in page.output.toPlainText()
    state = page.save_state()
    page.config.setPlainText("bad json")
    page.validate()
    assert "JSONDecodeError" in page.output.toPlainText()
    page.load_state(state)
    page.validate()
    assert '"valid": true' in page.output.toPlainText()


def test_binary_address_jump_and_exact_multiple_match_highlights(qtbot, tmp_path):
    source = tmp_path / "test.bin"
    source.write_bytes(b"ABABx")
    page = BinaryPage()
    qtbot.addWidget(page)
    page.base.setText("0x8000")
    page.load_file(str(source))
    page.jump_mode.setCurrentIndex(1)
    page.offset.setText("0x8002")
    page.refresh()
    assert page.view.toPlainText().splitlines()[1].startswith("0000000000000002")
    page.search_mode.setCurrentText("ASCII")
    page.search_text.setText("AB")
    page.search()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.offset.text() == "0x8000"
    assert "0x0, 0x2" in page.search_result.text()
    highlights = [selection.cursor.selectedText() for selection in page.view.extraSelections()]
    assert highlights == ["41 42", "AB", "41 42", "AB"]


def test_binary_explicit_overwrite_confirmation(qtbot, tmp_path, monkeypatch):
    source = tmp_path / "test.bin"
    source.write_bytes(b"abc")
    page = BinaryPage()
    qtbot.addWidget(page)
    page.load_file(str(source))
    page.document.edit(0, b"x")
    answers = [
        firmware_pages.QMessageBox.StandardButton.No,
        firmware_pages.QMessageBox.StandardButton.Yes,
    ]

    def confirm(*args):
        assert args[-1] == firmware_pages.QMessageBox.StandardButton.No
        return answers.pop(0)

    monkeypatch.setattr(firmware_pages.QMessageBox, "question", confirm)
    page.save_in_place()
    assert source.read_bytes() == b"abc"
    page.save_in_place()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert source.read_bytes() == b"xbc"
    assert source.with_name("test.bin.bak").read_bytes() == b"abc"


def test_flash_report_export(qtbot, tmp_path, monkeypatch):
    page = FlashPage()
    qtbot.addWidget(page)
    page._merged({"verified": True, "hashes": {"sha256": "test"}})
    destination = tmp_path / "report.json"
    monkeypatch.setattr(firmware_pages, "choose_output", lambda *args: str(destination))
    page.export_merge_report()
    assert '"verified": true' in destination.read_text()


def test_firmware_gui_parses_once_and_reuses_metadata(qtbot, tmp_path, monkeypatch):
    source = tmp_path / "once.hex"
    source.write_text(":03000000616263D7\n:00000001FF\n")
    original_open = firmware_pages.FirmwareImage.open
    calls = []

    def count_open(*args, **kwargs):
        calls.append(args[0])
        return original_open(*args, **kwargs)

    monkeypatch.setattr(firmware_pages.FirmwareImage, "open", count_open)
    page = FirmwarePage()
    qtbot.addWidget(page)
    page.load_file(str(source))
    qtbot.waitUntil(lambda: not page.task.busy)
    assert calls == [str(source)]
    assert page.analysis["sections"] is page.image.sections
    assert page.analysis["symbols"] is page.image.symbols
    assert page.analysis["metadata"] is page.image.metadata


def test_flash_page_uses_latest_table_and_loads_legacy_state(qtbot):
    page = FlashPage()
    qtbot.addWidget(page)
    page.load_state({"configuration": FlashLayout.example().to_json()})
    page.layout_editor.table.item(0, 0).setText("Table Boot")
    page.validate()
    assert page.map.layout_model.partitions[0].name == "Table Boot"
    page.layout_editor.table.item(0, 2).setText("bad size")
    page.validate()
    assert page.map.layout_model is None
    assert "bad size" in page.output.toPlainText()
    state = page.save_state()
    page.load_example()
    page.load_state(state)
    page.validate()
    assert "bad size" in page.output.toPlainText()


def test_flash_configuration_can_export_before_firmware_exists(qtbot, tmp_path, monkeypatch):
    page = FlashPage()
    qtbot.addWidget(page)
    missing = str(tmp_path / "future.bin")
    page.layout_editor.table.item(0, 6).setText(missing)
    destination = tmp_path / "layout.json"
    monkeypatch.setattr(firmware_pages, "choose_output", lambda *args: str(destination))
    page.export_layout()
    assert (
        FlashLayout.from_json(destination.read_text(), check_files=False).partitions[0].firmware
        == missing
    )
    page.validate()
    assert page.map.layout_model is None
