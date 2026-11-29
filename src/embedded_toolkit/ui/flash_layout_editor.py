"""A table and JSON editor sharing explicit, lossless source-of-truth rules."""

import csv
import io
import json
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QApplication,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from embedded_toolkit.core.flash import FlashLayout, Partition
from embedded_toolkit.core.registers import parse_int
from embedded_toolkit.ui.common import choose_input, editor, mono, tr

MAX_ROWS = 4096
MAX_CONFIG = 4 * 1024 * 1024
MAX_ADDRESS = 1 << 64


class LayoutTable(QTableWidget):
    """Standard editors plus bounded TSV copy/paste outside the active cell editor."""

    pasted = Signal()
    failed = Signal(str)

    def keyPressEvent(self, event) -> None:
        if self.state() != QAbstractItemView.State.EditingState:
            if event.matches(QKeySequence.StandardKey.Copy):
                self.copy_cells()
                return
            if event.matches(QKeySequence.StandardKey.Paste):
                self.paste_cells()
                return
        super().keyPressEvent(event)

    def copy_cells(self) -> None:
        indexes = self.selectedIndexes()
        if not indexes:
            return
        selected = {(index.row(), index.column()) for index in indexes}
        rows = range(min(row for row, _ in selected), max(row for row, _ in selected) + 1)
        columns = range(min(col for _, col in selected), max(col for _, col in selected) + 1)
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerows(
            [
                self.item(row, column).text()
                if (row, column) in selected and self.item(row, column) is not None
                else ""
                for column in columns
            ]
            for row in rows
        )
        output = stream.getvalue()
        if len(output.encode("utf-8")) > MAX_CONFIG:
            self.failed.emit(tr("复制数据超过 4 MiB", "Copied cells exceed 4 MiB"))
            return
        QApplication.clipboard().setText(output)

    def paste_cells(self) -> None:
        text = QApplication.clipboard().text()
        if not text:
            return
        if len(text.encode("utf-8")) > MAX_CONFIG:
            self.failed.emit(tr("粘贴数据超过 4 MiB", "Pasted cells exceed 4 MiB"))
            return
        try:
            values = list(csv.reader(io.StringIO(text, newline=""), delimiter="\t", strict=True))
        except csv.Error as exc:
            self.failed.emit(tr("无效表格文本: ", "Invalid table text: ") + str(exc))
            return
        if not values:
            return
        start_row, start_col = max(0, self.currentRow()), max(0, self.currentColumn())
        if start_row + len(values) > MAX_ROWS:
            self.failed.emit(tr("分区数量不能超过 4096", "Partition count cannot exceed 4096"))
            return
        if any(start_col + len(line) > self.columnCount() for line in values):
            self.failed.emit(tr("粘贴内容超出表格列范围", "Pasted data exceeds table columns"))
            return
        self.blockSignals(True)
        try:
            self.setRowCount(max(self.rowCount(), start_row + len(values)))
            for row, line in enumerate(values, start_row):
                for column, value in enumerate(line, start_col):
                    if column == 3:
                        continue  # End addresses are always derived, never user-written.
                    self.setItem(row, column, QTableWidgetItem(value))
        finally:
            self.blockSignals(False)
        self.pasted.emit()


class FlashLayoutEditor(QWidget):
    changed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._syncing = False
        self._source = "json"
        self.columns = [
            tr("名称", "Name"),
            tr("起始地址", "Start"),
            tr("大小", "Size"),
            tr("结束地址（不含）", "End (exclusive)"),
            tr("对齐", "Alignment"),
            tr("描述", "Description"),
            tr("固件 BIN 路径", "Firmware BIN path"),
            tr("填充值", "Fill"),
        ]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.tabs = QTabWidget()
        table_page = QWidget()
        table_layout = QVBoxLayout(table_page)
        form = QFormLayout()
        self.base, self.size, self.alignment = QLineEdit(), QLineEdit(), QLineEdit()
        top = QHBoxLayout()
        for control in (self.base, self.size, self.alignment):
            mono(control)
            control.textChanged.connect(self._table_changed)
            top.addWidget(control)
        form.addRow(tr("Flash 基地址 / 大小 / 对齐", "Flash base / size / alignment"), top)
        table_layout.addLayout(form)
        self.table = LayoutTable(0, 8)
        self.table.setHorizontalHeaderLabels(self.columns)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 120)
        self.table.setColumnWidth(1, 115)
        self.table.setColumnWidth(2, 100)
        self.table.setColumnWidth(3, 145)
        self.table.setColumnWidth(4, 95)
        self.table.setColumnWidth(5, 150)
        self.table.setColumnWidth(6, 220)
        self.table.setColumnWidth(7, 80)
        self.table.itemChanged.connect(self._table_changed)
        self.table.pasted.connect(self._pasted)
        self.table.failed.connect(self._set_status)
        table_layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        for text, action in (
            (tr("添加分区", "Add partition"), self.add_row),
            (tr("删除选中分区", "Remove selected partitions"), self.remove_rows),
            (tr("关联 BIN 文件", "Associate BIN file"), self.associate_bin),
        ):
            button = QPushButton(text)
            button.clicked.connect(action)
            buttons.addWidget(button)
        buttons.addStretch()
        table_layout.addLayout(buttons)
        self.tabs.addTab(table_page, tr("分区表格", "Partition table"))
        self.json_editor = editor()
        self.json_editor.textChanged.connect(self._json_changed)
        self.tabs.addTab(self.json_editor, "JSON")
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(self.tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        self.load_layout(FlashLayout.example())

    @property
    def source(self) -> str:
        return self._source

    def _set_status(self, text: str) -> None:
        self.status.setText(text)

    def _report(self, exc: Exception) -> None:
        source = tr("表格", "Table") if self._source == "table" else "JSON"
        self._set_status(
            f"{source}: {type(exc).__name__}: {exc}\n"
            + tr(
                "输入已保留；计算使用最新编辑来源，不会回退到旧配置。",
                "Input retained. Calculations use the latest edited source, never an older layout.",
            )
        )

    def _json_changed(self) -> None:
        if self._syncing:
            return
        self._source = "json"
        if self.tabs.currentIndex() == 0:
            self._sync_table()
        else:
            self._set_status(tr("JSON 已修改", "JSON modified"))
        self.changed.emit()

    def _table_changed(self, item=None) -> None:
        if self._syncing:
            return
        self._source = "table"
        if isinstance(item, QTableWidgetItem):
            self._update_end(item.row())
        self._set_status(
            tr(
                "表格已修改；切换 JSON 时校验并同步。",
                "Table modified; JSON sync validates on tab switch.",
            )
        )
        self.changed.emit()

    def _pasted(self) -> None:
        for row in range(self.table.rowCount()):
            self._update_end(row)
        self._table_changed()

    def _tab_changed(self, index: int) -> None:
        if self._syncing:
            return
        if index == 0 and self._source == "json":
            self._sync_table()
        elif index == 1 and self._source == "table":
            try:
                model = self.model(check_files=False)
                self._syncing = True
                self.json_editor.setPlainText(model.to_json())
                self._set_status(tr("表格已同步到 JSON", "Table synchronized to JSON"))
            except (ValueError, OSError, TypeError) as exc:
                self._report(exc)
            finally:
                self._syncing = False

    def _cell(self, row: int, column: int) -> str:
        item = self.table.item(row, column)
        return item.text() if item is not None else ""

    def _number(self, text: str, location: str, minimum: int, maximum: int) -> int:
        try:
            value = parse_int(text)
        except ValueError as exc:
            raise ValueError(f"{location}: {exc}") from exc
        if not minimum <= value <= maximum:
            raise ValueError(f"{location}: {value} outside [{minimum}, {maximum}]")
        return value

    def _row_location(self, row: int, column: int) -> str:
        return tr(
            f"第 {row + 1} 行 / {self.columns[column]}", f"Row {row + 1} / {self.columns[column]}"
        )

    def _row_number(self, row: int, column: int, minimum: int, maximum: int) -> int:
        return self._number(
            self._cell(row, column), self._row_location(row, column), minimum, maximum
        )

    def _update_end(self, row: int) -> None:
        if not 0 <= row < self.table.rowCount():
            return
        previous = self._syncing
        self._syncing = True
        try:
            start = self._row_number(row, 1, 0, MAX_ADDRESS - 1)
            size = self._row_number(row, 2, 1, MAX_ADDRESS)
            if start + size > MAX_ADDRESS:
                raise ValueError(self._row_location(row, 2) + ": address overflow")
            text, tooltip = (
                hex(start + size),
                tr("结束地址不包含在分区内", "End address is exclusive"),
            )
        except ValueError as exc:
            text, tooltip = "!", str(exc)
        item = QTableWidgetItem(text)
        item.setToolTip(tooltip)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, 3, item)
        self._syncing = previous

    def _table_model(self, check_files: bool) -> FlashLayout:
        if self.table.rowCount() > MAX_ROWS:
            raise ValueError("Partition count exceeds 4096")
        base = self._number(self.base.text(), "Flash base", 0, MAX_ADDRESS - 1)
        size = self._number(self.size.text(), "Flash size", 1, MAX_ADDRESS)
        alignment = self._number(self.alignment.text(), "Flash alignment", 1, MAX_ADDRESS)
        if base + size > MAX_ADDRESS:
            raise ValueError("Flash size: address range overflows 64 bits")
        if base % alignment:
            raise ValueError("Flash base: alignment error")
        if size % alignment:
            raise ValueError("Flash size: alignment error")
        partitions = []
        names = {}
        for row in range(self.table.rowCount()):
            name = self._cell(row, 0)
            if not name.strip():
                raise ValueError(self._row_location(row, 0) + ": name cannot be empty")
            if name in names:
                raise ValueError(
                    self._row_location(row, 0) + f": duplicate of row {names[name] + 1}"
                )
            names[name] = row
            start = self._row_number(row, 1, 0, MAX_ADDRESS - 1)
            part_size = self._row_number(row, 2, 1, MAX_ADDRESS)
            part_align = self._row_number(row, 4, 1, MAX_ADDRESS)
            fill = self._row_number(row, 7, 0, 255)
            if start < base or start + part_size > base + size:
                raise ValueError(self._row_location(row, 1) + ": partition exceeds Flash range")
            if start % part_align or start % alignment:
                raise ValueError(self._row_location(row, 1) + ": start alignment error")
            if part_size % part_align or part_size % alignment:
                raise ValueError(self._row_location(row, 2) + ": size alignment error")
            firmware = self._cell(row, 6)
            if check_files and firmware:
                try:
                    file_size = Path(firmware).stat().st_size
                    if not Path(firmware).is_file():
                        raise ValueError("firmware is not a regular file")
                    if file_size > part_size:
                        raise ValueError(f"firmware {file_size} exceeds partition size {part_size}")
                except (OSError, ValueError) as exc:
                    raise ValueError(f"{self._row_location(row, 6)}: {exc}") from exc
            partitions.append(
                Partition(name, start, part_size, part_align, self._cell(row, 5), firmware, fill)
            )
        previous_end, previous_row = base, -1
        for row, part in sorted(enumerate(partitions), key=lambda pair: pair[1].start):
            if part.start < previous_end:
                raise ValueError(self._row_location(row, 1) + f": overlaps row {previous_row + 1}")
            previous_end, previous_row = part.end, row
        model = FlashLayout(base, size, alignment, partitions)
        model.validate(check_files=check_files)
        if len(model.to_json().encode("utf-8")) > MAX_CONFIG:
            raise ValueError("Flash configuration exceeds 4 MiB")
        return model

    def model(self, check_files: bool = True) -> FlashLayout:
        self._commit_cell_editor()
        if self._source == "table":
            return self._table_model(check_files)
        text = self.json_editor.toPlainText()
        if len(text.encode("utf-8")) > MAX_CONFIG:
            raise ValueError("Flash configuration exceeds 4 MiB")
        return FlashLayout.from_json(text, check_files=check_files)

    def _commit_cell_editor(self, commit: bool = True) -> None:
        if self.table.state() == QAbstractItemView.State.EditingState:
            active = self.table.indexWidget(self.table.currentIndex())
            if active is not None:
                if commit:
                    self.table.commitData(active)
                self.table.closeEditor(active, QAbstractItemDelegate.EndEditHint.NoHint)

    def _load_table(self, model: FlashLayout) -> None:
        previous = self._syncing
        self._syncing = True
        self.table.blockSignals(True)
        try:
            self.base.setText(hex(model.base))
            self.size.setText(hex(model.size))
            self.alignment.setText(hex(model.alignment))
            self.table.setRowCount(len(model.partitions))
            for row, part in enumerate(model.partitions):
                values = (
                    part.name,
                    hex(part.start),
                    hex(part.size),
                    hex(part.end),
                    hex(part.alignment),
                    part.description,
                    part.firmware,
                    hex(part.fill),
                )
                for column, value in enumerate(values):
                    self.table.setItem(row, column, QTableWidgetItem(value))
                self._update_end(row)
        finally:
            self.table.blockSignals(False)
            self._syncing = previous

    def _sync_table(self) -> None:
        try:
            self._load_table(self.model(check_files=False))
            self._set_status(tr("JSON 已同步到表格", "JSON synchronized to table"))
        except (ValueError, TypeError, OSError) as exc:
            self._report(exc)

    def set_json(self, text: str) -> None:
        if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_CONFIG:
            raise ValueError("Flash configuration must be text of at most 4 MiB")
        self.json_editor.setPlainText(text)

    def load_layout(self, model: FlashLayout) -> None:
        model.validate(check_files=False)
        if len(model.partitions) > MAX_ROWS:
            raise ValueError("Partition count exceeds 4096")
        text = model.to_json()
        if len(text.encode("utf-8")) > MAX_CONFIG:
            raise ValueError("Flash configuration exceeds 4 MiB")
        self._commit_cell_editor(commit=False)
        self._syncing = True
        try:
            self._load_table(model)
            self.json_editor.setPlainText(text)
            self._source = "json"
            self._set_status(tr("布局已加载", "Layout loaded"))
        finally:
            self._syncing = False
        self.changed.emit()

    def add_row(self) -> bool:
        if self.table.rowCount() >= MAX_ROWS:
            self._set_status(tr("分区数量不能超过 4096", "Partition count cannot exceed 4096"))
            return False
        row = self.table.rowCount()
        start = self.base.text()
        if row:
            try:
                start = hex(parse_int(self._cell(row - 1, 1)) + parse_int(self._cell(row - 1, 2)))
            except ValueError:
                start = ""
        values = (
            f"Partition {row + 1}",
            start,
            self.alignment.text(),
            "",
            self.alignment.text(),
            "",
            "",
            "0xFF",
        )
        self.table.blockSignals(True)
        try:
            self.table.insertRow(row)
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
            self._update_end(row)
        finally:
            self.table.blockSignals(False)
        self.table.setCurrentCell(row, 0)
        self._table_changed()
        return True

    def remove_rows(self) -> None:
        rows = sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True)
        if not rows and self.table.currentRow() >= 0:
            rows = [self.table.currentRow()]
        for row in rows:
            self.table.removeRow(row)
        if rows:
            self._table_changed()
        else:
            self._set_status(tr("请选择分区", "Select a partition"))

    def associate_bin(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            self._set_status(tr("请选择分区", "Select a partition"))
            return
        if path := choose_input(self, "Binary firmware (*.bin);;All files (*)"):
            self.table.setItem(row, 6, QTableWidgetItem(path))

    def save_state(self) -> dict:
        self._commit_cell_editor()
        state = {
            "version": 1,
            "source": self._source,
            "active_tab": self.tabs.currentIndex(),
            "base": self.base.text(),
            "size": self.size.text(),
            "alignment": self.alignment.text(),
            "rows": [
                [self._cell(row, col) for col in range(8)] for row in range(self.table.rowCount())
            ],
            "json": self.json_editor.toPlainText(),
        }
        self._validate_state(state)
        return state

    def _validate_state(self, state: dict) -> None:
        if (
            not isinstance(state, dict)
            or type(state.get("version")) is not int
            or state.get("version") != 1
        ):
            raise ValueError("Unsupported Flash editor state version")
        if set(state) != {
            "version",
            "source",
            "active_tab",
            "base",
            "size",
            "alignment",
            "rows",
            "json",
        }:
            raise ValueError("Flash editor state contains missing or unknown fields")
        if (
            state.get("source") not in ("json", "table")
            or type(state.get("active_tab")) is not int
            or state["active_tab"] not in (0, 1)
        ):
            raise ValueError("Invalid Flash editor source/tab")
        if any(
            not isinstance(state.get(key), str) for key in ("base", "size", "alignment", "json")
        ):
            raise ValueError("Flash editor fields must contain raw text")
        rows = state.get("rows")
        if not isinstance(rows, list) or len(rows) > MAX_ROWS:
            raise ValueError("Flash editor rows must be an array of at most 4096 entries")
        if any(
            not isinstance(row, list)
            or len(row) != 8
            or any(not isinstance(cell, str) for cell in row)
            for row in rows
        ):
            raise ValueError("Flash editor rows must contain exactly eight text cells")
        if len(json.dumps(state, ensure_ascii=False).encode("utf-8")) > MAX_CONFIG:
            raise ValueError(
                "Flash editor state exceeds 4 MiB; reduce the configuration before saving"
            )

    def load_state(self, state: dict) -> None:
        if not state:
            return
        self._validate_state(state)
        self._commit_cell_editor(commit=False)
        self._syncing = True
        self.table.blockSignals(True)
        try:
            self.base.setText(state["base"])
            self.size.setText(state["size"])
            self.alignment.setText(state["alignment"])
            self.table.setRowCount(len(state["rows"]))
            for row, values in enumerate(state["rows"]):
                for column, value in enumerate(values):
                    self.table.setItem(row, column, QTableWidgetItem(value))
                self._update_end(row)
            self.json_editor.setPlainText(state["json"])
            self.tabs.setCurrentIndex(state["active_tab"])
            self._source = state["source"]
        finally:
            self.table.blockSignals(False)
            self._syncing = False
        self._set_status(tr("已恢复原始编辑输入", "Raw editor input restored"))
        self.changed.emit()
