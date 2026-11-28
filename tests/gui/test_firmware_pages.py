import pytest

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
