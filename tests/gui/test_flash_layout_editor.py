import copy
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLineEdit, QTableWidgetItem

from embedded_toolkit.core.flash import FlashLayout, Partition, merge_image
from embedded_toolkit.ui import flash_layout_editor
from embedded_toolkit.ui.flash_layout_editor import MAX_CONFIG, FlashLayoutEditor


def make_editor(qtbot, model=None):
    page = FlashLayoutEditor()
    qtbot.addWidget(page)
    page.load_layout(
        model or FlashLayout(0x1000, 0x1000, 0x100, [Partition("APP", 0x1000, 0x800, 0x100)])
    )
    return page


def cell(page, row, column, text):
    page.table.setItem(row, column, QTableWidgetItem(text))


def test_default_model_and_computed_end(qtbot):
    page = make_editor(qtbot)
    assert page.model().base == 0x1000
    assert page.table.item(0, 3).text() == "0x1800"
    assert not page.table.item(0, 3).flags() & Qt.ItemFlag.ItemIsEditable
    cell(page, 0, 2, "0b10000000000")
    assert page.source == "table"
    assert page.table.item(0, 3).text() == "0x1400"
    assert page.model().partitions[0].size == 1024
    cell(page, 0, 2, "wrong")
    assert page.table.item(0, 3).text() == "!"
    assert "wrong" in page.table.item(0, 3).toolTip()


def test_table_json_latest_source_wins_both_directions(qtbot):
    page = make_editor(qtbot)
    cell(page, 0, 0, "TABLE APP")
    page.tabs.setCurrentIndex(1)
    assert json.loads(page.json_editor.toPlainText())["partitions"][0]["name"] == "TABLE APP"
    new = FlashLayout(0x2000, 0x2000, 1, [Partition("JSON APP", 0x2100, 0x100)])
    page.json_editor.setPlainText(new.to_json())
    assert page.source == "json"
    assert page.model().base == 0x2000
    page.tabs.setCurrentIndex(0)
    assert page.table.item(0, 0).text() == "JSON APP"
    cell(page, 0, 0, "LATEST TABLE")
    assert page.model().partitions[0].name == "LATEST TABLE"
    assert page.json_editor.toPlainText() == new.to_json()


def test_hidden_json_assignment_legacy_config_refreshes_table(qtbot):
    page = make_editor(qtbot)
    replacement = FlashLayout(0, 256, partitions=[Partition("legacy", 0, 16)])
    page.json_editor.setPlainText(replacement.to_json())
    assert page.table.item(0, 0).text() == "legacy"
    assert page.base.text() == "0x0"
    assert page.model().partitions[0].name == "legacy"


def test_invalid_table_never_falls_back_to_old_json(qtbot):
    page = make_editor(qtbot)
    old_json = page.json_editor.toPlainText()
    cell(page, 0, 1, "bad input")
    page.tabs.setCurrentIndex(1)
    assert page.json_editor.toPlainText() == old_json
    assert page.table.item(0, 1).text() == "bad input"
    assert "保留" in page.status.text() or "retained" in page.status.text()
    with pytest.raises(ValueError, match="bad input"):
        page.model()
    state = page.save_state()
    restored = make_editor(qtbot)
    restored.load_state(state)
    assert restored.source == "table"
    assert restored.table.item(0, 1).text() == "bad input"
    assert restored.json_editor.toPlainText() == old_json
    with pytest.raises(ValueError, match="bad input"):
        restored.model()


def test_invalid_json_keeps_raw_input_and_does_not_replace_table(qtbot):
    page = make_editor(qtbot)
    page.tabs.setCurrentIndex(1)
    page.set_json('{"broken":')
    page.tabs.setCurrentIndex(0)
    assert page.table.item(0, 0).text() == "APP"
    with pytest.raises(json.JSONDecodeError):
        page.model()
    restored = make_editor(qtbot)
    restored.load_state(page.save_state())
    assert restored.json_editor.toPlainText() == '{"broken":'
    assert restored.source == "json"
    with pytest.raises(json.JSONDecodeError):
        restored.model()


@pytest.mark.parametrize(
    "column,value", [(1, "-1"), (2, "0"), (4, "0"), (7, "0x100"), (7, "-1"), (2, "1<<10")]
)
def test_numeric_errors_locate_exact_row_and_column(qtbot, column, value):
    page = make_editor(qtbot)
    cell(page, 0, column, value)
    with pytest.raises(ValueError) as exc:
        page.model()
    assert "1" in str(exc.value)
    assert page.columns[column] in str(exc.value)


def test_overlap_duplicate_and_alignment_errors(qtbot):
    page = make_editor(qtbot)
    assert page.add_row()
    cell(page, 1, 1, "0x1700")
    with pytest.raises(ValueError, match="overlaps row 1"):
        page.model()
    cell(page, 1, 1, "0x1800")
    cell(page, 1, 0, "APP")
    with pytest.raises(ValueError, match="duplicate"):
        page.model()
    cell(page, 1, 0, "DATA")
    cell(page, 1, 1, "0x1801")
    with pytest.raises(ValueError, match="start alignment"):
        page.model()
    cell(page, 1, 1, "0x1800")
    cell(page, 1, 2, "0x101")
    with pytest.raises(ValueError, match="size alignment"):
        page.model()


@pytest.mark.parametrize(
    "name,text,expected",
    [
        ("base", "bad", "Flash base"),
        ("size", "0", "Flash size"),
        ("alignment", "0", "Flash alignment"),
        ("base", "0x1001", "Flash base: alignment"),
        ("size", "0x1001", "Flash size: alignment"),
        ("base", "0xFFFFFFFFFFFFFF00", "overflows"),
    ],
)
def test_top_level_input_errors(qtbot, name, text, expected):
    page = make_editor(qtbot)
    getattr(page, name).setText(text)
    with pytest.raises(ValueError, match=expected):
        page.model()


def test_missing_firmware_can_edit_but_cannot_merge(qtbot, tmp_path):
    missing = tmp_path / "not-yet-built.bin"
    model = FlashLayout(0, 256, partitions=[Partition("APP", 0, 128, firmware=str(missing))])
    page = make_editor(qtbot, model)
    assert page.model(check_files=False).partitions[0].firmware == str(missing)
    cell(page, 0, 0, "TABLE APP")
    with pytest.raises(ValueError) as exc:
        page.model()
    assert page.columns[6] in str(exc.value)
    assert "1" in str(exc.value)
    assert page.model(check_files=False).partitions[0].name == "TABLE APP"
    page.tabs.setCurrentIndex(1)
    assert "TABLE APP" in page.json_editor.toPlainText()
    missing.write_bytes(b"x" * 129)
    with pytest.raises(ValueError, match="exceeds"):
        page.model()
    missing.write_bytes(b"test")
    output = tmp_path / "image.bin"
    report = merge_image(page.model(), output)
    assert report["verified"]
    assert output.read_bytes() == b"test" + b"\xff" * 252


def test_add_remove_and_associate_file(qtbot, tmp_path, monkeypatch):
    page = make_editor(qtbot)
    path = tmp_path / "app.bin"
    path.write_bytes(b"1234")
    monkeypatch.setattr(flash_layout_editor, "choose_input", lambda *args: str(path))
    page.table.setCurrentCell(0, 0)
    page.associate_bin()
    assert page.model().partitions[0].firmware == str(path)
    assert page.add_row()
    assert page.table.rowCount() == 2
    assert page.model().partitions[1].start == 0x1800
    page.remove_rows()
    assert page.table.rowCount() == 1
    page.table.clearSelection()
    page.table.setCurrentCell(-1, -1)
    page.associate_bin()
    assert "选择" in page.status.text() or "Select" in page.status.text()


def test_tsv_copy_paste_and_readonly_end(qtbot):
    page = make_editor(qtbot)
    page.table.selectRow(0)
    page.table.copy_cells()
    copied = QApplication.clipboard().text()
    assert "APP\t0x1000\t0x800\t0x1800" in copied
    page.table.setCurrentCell(0, 0)
    QApplication.clipboard().setText("NEW APP\t0x1000\t0x400\twrong-end\t0x100\tCopied\t\t0xAA")
    page.table.paste_cells()
    assert page.model().partitions[0].name == "NEW APP"
    assert page.model().partitions[0].fill == 0xAA
    assert page.table.item(0, 3).text() == "0x1400"
    assert not page.table.item(0, 3).flags() & Qt.ItemFlag.ItemIsEditable
    before = page.save_state()
    QApplication.clipboard().setText("\t".join(["x"] * 9))
    page.table.paste_cells()
    assert "范围" in page.status.text() or "columns" in page.status.text()
    assert page.save_state() == before


def test_active_standard_cell_editor_commits_before_model(qtbot):
    page = make_editor(qtbot)
    page.resize(1000, 500)
    page.show()
    page.table.setCurrentCell(0, 0)
    page.table.editItem(page.table.item(0, 0))
    editor = page.table.findChild(QLineEdit)
    assert editor is not None
    editor.selectAll()
    qtbot.keyClicks(editor, "active edit")
    assert page.model().partitions[0].name == "active edit"


def test_tsv_roundtrip_preserves_multiline_description_and_quotes(qtbot):
    page = make_editor(qtbot)
    description = 'line one\nline two\t"quoted"'
    cell(page, 0, 5, description)
    page.table.selectRow(0)
    page.table.copy_cells()
    copied = QApplication.clipboard().text()
    cell(page, 0, 5, "changed")
    page.table.setCurrentCell(0, 0)
    QApplication.clipboard().setText(copied)
    page.table.paste_cells()
    assert page.model().partitions[0].description == description


def test_uncommitted_invalid_cell_is_saved_and_restored(qtbot):
    page = make_editor(qtbot)
    page.show()
    page.table.setCurrentCell(0, 1)
    page.table.editItem(page.table.item(0, 1))
    active = page.table.indexWidget(page.table.currentIndex())
    active.setText("unfinished invalid value")
    state = page.save_state()
    restored = make_editor(qtbot)
    restored.load_state(state)
    assert restored.table.item(0, 1).text() == "unfinished invalid value"
    with pytest.raises(ValueError, match="unfinished invalid value"):
        restored.model()


def test_4096_row_and_utf8_size_limits(qtbot):
    page = make_editor(qtbot)
    page.table.setRowCount(4096)
    assert not page.add_row()
    assert page.table.rowCount() == 4096
    with pytest.raises(ValueError, match="4 MiB"):
        page.set_json("中" * (MAX_CONFIG // 3 + 1))
    page.json_editor.setPlainText("x" * (MAX_CONFIG + 1))
    with pytest.raises(ValueError, match="4 MiB"):
        page.model()


@pytest.mark.parametrize(
    "mutation",
    [
        {"version": True},
        {"source": "invalid"},
        {"active_tab": True},
        {"rows": [["bad"]]},
        {"base": 5},
        {"extra": "key"},
    ],
)
def test_invalid_state_rejected_before_touching_existing_edits(qtbot, mutation):
    page = make_editor(qtbot)
    state = page.save_state()
    invalid = copy.deepcopy(state)
    invalid.update(mutation)
    with pytest.raises(ValueError):
        page.load_state(invalid)
    assert page.save_state() == state


def test_state_size_limit_keeps_current_inputs(qtbot):
    page = make_editor(qtbot)
    state = page.save_state()
    state["rows"][0][5] = "x" * MAX_CONFIG
    with pytest.raises(ValueError, match="4 MiB"):
        page.load_state(state)
    assert page.table.item(0, 5).text() == ""
