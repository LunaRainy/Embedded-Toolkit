"""Usable firmware, paged binary and Flash workspaces backed by pure core services."""

import json
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from embedded_toolkit.core.binary import BinaryEditor, compare_files
from embedded_toolkit.core.files import parse_hex
from embedded_toolkit.core.firmware import (
    FirmwareImage,
    analyze_image,
    export_binary,
    export_hex,
    export_plan,
)
from embedded_toolkit.core.flash import FlashLayout, merge_image
from embedded_toolkit.ui.common import (
    TaskPanel,
    choose_input,
    choose_output,
    editor,
    error,
    page_layout,
    safe_save_text,
    tr,
)
from embedded_toolkit.ui.flash_layout_editor import FlashLayoutEditor


def number(text: str) -> int:
    text = text.strip()
    return int(text, 0) if text.lower().startswith(("0x", "0b", "0o")) else int(text, 10)


def button(text: str, callback) -> QPushButton:
    result = QPushButton(text)
    result.clicked.connect(callback)
    return result


def row(layout, *widgets) -> QHBoxLayout:
    result = QHBoxLayout()
    for widget in widgets:
        result.addWidget(widget)
    layout.addLayout(result)
    return result


class FirmwarePage(QWidget):
    def __init__(self):
        super().__init__()
        self.image = None
        self.analysis = None
        layout = page_layout(
            self,
            tr("固件分析", "Firmware analysis"),
            tr(
                "BIN / Intel HEX / ELF32 / ELF64 · 文件数据与运行时内存分别统计",
                "BIN / Intel HEX / ELF32 / ELF64 · File bytes and runtime memory are distinct",
            ),
        )
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.base = QLineEdit()
        self.base.setPlaceholderText(tr("BIN 基地址（留空=未知）", "BIN base (blank = unknown)"))
        row(layout, self.path, self.base, button(tr("打开固件", "Open firmware"), self.open_file))
        self.address_type = QComboBox()
        self.address_type.addItems(["physical", "virtual"])
        self.start = QLineEdit()
        self.start.setPlaceholderText(tr("起始地址（自动）", "Start address (auto)"))
        self.end = QLineEdit()
        self.end.setPlaceholderText(tr("结束地址，不含（自动）", "End address, exclusive (auto)"))
        self.fill = QLineEdit("0xFF")
        self.fill.setMaximumWidth(85)
        row(
            layout,
            self.address_type,
            self.start,
            self.end,
            self.fill,
            button(tr("导出 BIN", "Export BIN"), lambda: self.convert(False)),
            button(tr("导出 HEX", "Export HEX"), lambda: self.convert(True)),
        )
        tabs = QTabWidget()
        self.output = editor(readonly=True)
        tabs.addTab(self.output, tr("元数据 / 哈希", "Metadata / hashes"))
        self.sections = QTableWidget(0, 5)
        self.sections.setHorizontalHeaderLabels(
            [
                tr("Section", "Section"),
                "Runtime VMA",
                "File bytes",
                "Memory bytes",
                tr("大小比例", "Size"),
            ]
        )
        self.sections.horizontalHeader().setStretchLastSection(True)
        tabs.addTab(self.sections, tr("Section 统计", "Sections"))
        self.symbols = editor(readonly=True)
        tabs.addTab(self.symbols, tr("符号表", "Symbols"))
        layout.addWidget(tabs, 1)
        self.task = TaskPanel()
        layout.addWidget(self.task)

    def open_file(self) -> None:
        path = choose_input(self, "Firmware (*.bin *.hex *.ihex *.elf *.axf *.out);;All files (*)")
        if path:
            self.load_file(path)

    def load_file(self, path: str) -> None:
        try:
            base = number(self.base.text()) if self.base.text().strip() else None

            def analyze(progress, cancel):
                image = FirmwareImage.open(path, base, cancel=cancel)
                return image, analyze_image(image, progress=progress, cancel=cancel)

            self.task.run(analyze, self._loaded)
        except Exception as exc:
            error(self, exc)

    def _loaded(self, result) -> None:
        self.image, self.analysis = result
        self.path.setText(str(self.image.path))
        metadata = {
            key: value for key, value in self.analysis.items() if key not in ("sections", "symbols")
        }
        self.output.setPlainText(json.dumps(metadata, ensure_ascii=False, indent=2, default=str))
        sections = self.analysis["sections"]
        self.sections.setRowCount(len(sections))
        maximum = max((s["memory_size"] for s in sections), default=1) or 1
        for index, section in enumerate(sections):
            for column, value in enumerate(
                (
                    section["name"],
                    f"0x{section['sh_addr']:X}",
                    section["file_size"],
                    section["memory_size"],
                )
            ):
                self.sections.setItem(index, column, QTableWidgetItem(str(value)))
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(round(section["memory_size"] * 1000 / maximum))
            bar.setFormat(f"{section['memory_size']} B")
            self.sections.setCellWidget(index, 4, bar)
        self.sections.resizeColumnsToContents()
        self.symbols.setPlainText(json.dumps(self.analysis["symbols"], indent=2, default=str))

    def convert(self, as_hex: bool) -> None:
        try:
            if self.image is None:
                raise ValueError(tr("请先打开固件", "Open firmware first"))
            address_type = self.address_type.currentText()
            start = number(self.start.text()) if self.start.text().strip() else None
            end = number(self.end.text()) if self.end.text().strip() else None
            plan = export_plan(
                self.image, start, end, address_type=address_type, fill=number(self.fill.text())
            )
            confirmation = (
                f"{plan['start']:#x} .. {plan['end']:#x} (exclusive)\n"
                f"BIN span: {plan['size']:,} bytes\nFill: {plan['fill']:#04x}\n"
                f"Address type: {address_type}\nMemory-only tails: excluded"
            )
            if as_hex:
                confirmation += "\nHEX: sparse records; holes omitted (no fill records)"
            if (
                QMessageBox.question(self, tr("确认转换范围", "Confirm conversion"), confirmation)
                != QMessageBox.StandardButton.Yes
            ):
                return
            destination = choose_output(self, "Intel HEX (*.hex)" if as_hex else "Binary (*.bin)")
            if not destination:
                return
            image = self.image
            if as_hex:
                self.task.run(
                    lambda progress, cancel: export_hex(
                        image,
                        destination,
                        start=start,
                        end=end,
                        address_type=address_type,
                        overwrite=True,
                        progress=progress,
                        cancel=cancel,
                    ),
                    lambda _: None,
                )
            else:
                self.task.run(
                    lambda progress, cancel: export_binary(
                        image,
                        destination,
                        start,
                        end,
                        fill=plan["fill"],
                        address_type=address_type,
                        overwrite=True,
                        progress=progress,
                        cancel=cancel,
                    ),
                    lambda _: None,
                )
        except Exception as exc:
            error(self, exc)


class BinaryPage(QWidget):
    def __init__(self):
        super().__init__()
        self.document = None
        self.report = None
        self.search_results = []
        self.search_length = 0
        layout = page_layout(
            self,
            tr("二进制编辑与比较", "Binary editor and comparison"),
            tr(
                "分页读取 · 修改后另存为 · 差异区间为左闭右开",
                "Paged reads · Save changes as a new file · Half-open difference intervals",
            ),
        )
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        view = QWidget()
        content = QVBoxLayout(view)
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.base = QLineEdit("0x0")
        self.base.setMaximumWidth(140)
        row(
            content,
            self.path,
            QLabel(tr("基地址", "Base")),
            self.base,
            button(tr("打开 BIN", "Open BIN"), self.open_file),
            button(tr("另存为", "Save as"), self.save),
            button(tr("覆盖源文件…", "Replace source…"), self.save_in_place),
        )
        self.offset = QLineEdit("0")
        self.jump_mode = QComboBox()
        self.jump_mode.addItem(tr("偏移", "Offset"), "offset")
        self.jump_mode.addItem(tr("地址", "Address"), "address")
        self.width = QComboBox()
        self.width.addItems(["8", "16", "32"])
        self.width.setCurrentText("16")
        row(
            content,
            self.jump_mode,
            self.offset,
            self.width,
            button(tr("跳转", "Go"), self.refresh),
            button("◀", lambda: self.move(-1)),
            button("▶", lambda: self.move(1)),
            button(tr("撤销", "Undo"), lambda: self.history(False)),
            button(tr("重做", "Redo"), lambda: self.history(True)),
        )
        self.search_text = QLineEdit()
        self.search_mode = QComboBox()
        self.search_mode.addItems(["HEX", "ASCII"])
        self.search_result = QLabel()
        self.search_result.setWordWrap(True)
        row(
            content,
            self.search_text,
            self.search_mode,
            button(tr("搜索（最多 10000 项）", "Search (max 10000)"), self.search),
            button(tr("修改记录", "Changes"), self.show_changes),
        )
        self.edit_offset = QLineEdit("0")
        self.edit_offset.setMaximumWidth(140)
        self.edit_bytes = QLineEdit()
        self.edit_bytes.setPlaceholderText("01 02 03 04")
        self.fill_length = QLineEdit("1")
        self.fill_length.setMaximumWidth(90)
        row(
            content,
            QLabel(tr("修改偏移", "Edit offset")),
            self.edit_offset,
            self.edit_bytes,
            button(tr("写入 HEX", "Write HEX"), self.edit),
        )
        row(
            content,
            QLabel(tr("长度", "Length")),
            self.fill_length,
            button(tr("填充首字节", "Fill first byte"), self.fill_range),
            button(tr("导出范围", "Export range"), self.export_range),
        )
        self.view = editor(readonly=True)
        content.addWidget(self.view, 1)
        content.addWidget(self.search_result)
        tabs.addTab(view, tr("HEX 编辑器", "HEX editor"))
        comparison = QWidget()
        compare_layout = QVBoxLayout(comparison)
        self.left_path = QLineEdit()
        self.right_path = QLineEdit()
        self.left_base = QLineEdit("0")
        self.right_base = QLineEdit("0")
        row(
            compare_layout,
            self.left_path,
            button(tr("选择左文件", "Left file"), lambda: self.choose_compare(True)),
            self.left_base,
        )
        row(
            compare_layout,
            self.right_path,
            button(tr("选择右文件", "Right file"), lambda: self.choose_compare(False)),
            self.right_base,
        )
        self.compare_mode = QComboBox()
        self.compare_mode.addItems(["offset", "address"])
        self.ignore = QLineEdit()
        self.ignore.setPlaceholderText(
            tr("忽略范围，例如 0x10:0x20,0x30:0x40", "Ignore ranges: 0x10:0x20,0x30:0x40")
        )
        row(
            compare_layout,
            self.compare_mode,
            self.ignore,
            button(tr("开始比较", "Compare"), self.compare),
            button(tr("导出报告", "Export report"), self.export_report),
        )
        self.compare_output = editor(readonly=True)
        compare_layout.addWidget(self.compare_output, 1)
        tabs.addTab(comparison, tr("文件比较", "Compare files"))
        self.task = TaskPanel()
        layout.addWidget(self.task)

    def open_file(self) -> None:
        path = choose_input(self)
        if path:
            self.load_file(path)

    def load_file(self, path: str) -> None:
        try:
            self.document = BinaryEditor(path, number(self.base.text()))
            self.search_results = []
            self.path.setText(path)
            self.set_offset(0)
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def require_document(self) -> BinaryEditor:
        if self.document is None:
            raise ValueError(tr("请先打开文件", "Open a file first"))
        return self.document

    def refresh(self) -> None:
        try:
            self.view.setPlainText(
                self.require_document().page(
                    self.current_offset(), width=int(self.width.currentText())
                )
            )
            self.highlight_matches()
        except Exception as exc:
            error(self, exc)

    def move(self, direction: int) -> None:
        try:
            if self.document is None:
                return
            offset = min(
                self.document.size,
                max(0, self.current_offset() + direction * 128 * int(self.width.currentText())),
            )
            self.set_offset(offset)
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def current_offset(self) -> int:
        value = number(self.offset.text())
        return (
            value - self.require_document().base
            if self.jump_mode.currentData() == "address"
            else value
        )

    def set_offset(self, offset: int) -> None:
        value = (
            offset + self.require_document().base
            if self.jump_mode.currentData() == "address"
            else offset
        )
        self.offset.setText(hex(value))

    def edit(self) -> None:
        try:
            self.require_document().edit(
                number(self.edit_offset.text()), parse_hex(self.edit_bytes.text())
            )
            self.search_results = []
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def fill_range(self) -> None:
        try:
            data = parse_hex(self.edit_bytes.text())
            if not data:
                raise ValueError("Fill requires a HEX byte")
            self.require_document().fill(
                number(self.edit_offset.text()), number(self.fill_length.text()), data[0]
            )
            self.search_results = []
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def history(self, redo: bool) -> None:
        try:
            document = self.require_document()
            document.redo() if redo else document.undo()
            self.search_results = []
            self.refresh()
        except Exception as exc:
            error(self, exc)

    def show_changes(self) -> None:
        try:
            lines = [
                f"{offset:#x} ({len(after)} B): {before[:64].hex(' ')} -> {after[:64].hex(' ')}"
                + (" ... [64-byte preview]" if len(after) > 64 else "")
                for offset, before, after in self.require_document().history
            ]
            lines.insert(0, f"Undo records evicted: {self.require_document().undo_evicted}")
            self.view.setPlainText("\n".join(lines) or tr("无修改", "No changes"))
        except Exception as exc:
            error(self, exc)

    def search(self) -> None:
        try:
            document = self.require_document()
            data = (
                parse_hex(self.search_text.text())
                if self.search_mode.currentText() == "HEX"
                else self.search_text.text().encode("ascii")
            )
            self.search_length = len(data)
            self.task.run(
                lambda progress, cancel: document.search(data, progress=progress, cancel=cancel),
                self._searched,
            )
        except Exception as exc:
            error(self, exc)

    def _searched(self, results: list[int]) -> None:
        self.search_results = results
        if results:
            self.set_offset(results[0])
            self.refresh()
        else:
            self.view.setExtraSelections([])
        self.search_result.setText(
            tr("匹配偏移: ", "Matching offsets: ")
            + ", ".join(hex(value) for value in results[:8])
            + (f" … ({len(results)}; limit 10000)" if len(results) > 8 else "")
        )

    def highlight_matches(self) -> None:
        selections = []
        page_start = self.current_offset()
        width = int(self.width.currentText())
        page_end = min(self.require_document().size, page_start + width * 128)
        for hit in self.search_results:
            left, right = max(page_start, hit), min(page_end, hit + self.search_length)
            while left < right:
                line, column = divmod(left - page_start, width)
                count = min(right - left, width - column)
                block = self.view.document().findBlockByNumber(line + 1)
                for start, length in (
                    (36 + column * 3, count * 3 - 1),
                    (36 + width * 3 + 1 + column, count),
                ):
                    selection = QTextEdit.ExtraSelection()
                    selection.cursor = QTextCursor(self.view.document())
                    selection.cursor.setPosition(block.position() + start)
                    selection.cursor.setPosition(
                        block.position() + start + length, QTextCursor.MoveMode.KeepAnchor
                    )
                    selection.format = QTextCharFormat()
                    selection.format.setBackground(QColor("#96752a"))
                    selections.append(selection)
                left += count
        self.view.setExtraSelections(selections)

    def save(self) -> None:
        try:
            document = self.require_document()
            path = choose_output(self, "Binary (*.bin)")
            if path:
                self.task.run(
                    lambda progress, cancel: document.save_as(
                        path, overwrite=True, progress=progress, cancel=cancel
                    ),
                    lambda _: None,
                )
        except Exception as exc:
            error(self, exc)

    def save_in_place(self) -> None:
        try:
            document = self.require_document()
            answer = QMessageBox.question(
                self,
                tr("确认覆盖源文件", "Confirm source replacement"),
                tr(
                    "将覆盖源文件，并保留不覆盖现有备份的 .bak 文件。继续？",
                    "Replace the source and preserve a unique .bak backup. Continue?",
                )
                + f"\n{document.path}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.task.run(
                    lambda progress, cancel: document.save_in_place(
                        confirmed=True, backup=True, progress=progress, cancel=cancel
                    ),
                    self._replaced,
                )
        except Exception as exc:
            error(self, exc)

    def _replaced(self, backup_path) -> None:
        self.search_results = []
        self.refresh()
        self.search_result.setText(tr("备份: ", "Backup: ") + str(backup_path))

    def export_range(self) -> None:
        try:
            document = self.require_document()
            offset, length = number(self.edit_offset.text()), number(self.fill_length.text())
            path = choose_output(self)
            if path:
                self.task.run(
                    lambda progress, cancel: document.export_range(
                        path, offset, length, overwrite=True, progress=progress, cancel=cancel
                    ),
                    lambda _: None,
                )
        except Exception as exc:
            error(self, exc)

    def choose_compare(self, left: bool) -> None:
        path = choose_input(self)
        if path:
            (self.left_path if left else self.right_path).setText(path)

    def compare(self) -> None:
        try:
            ranges = []
            for value in self.ignore.text().split(","):
                if value.strip():
                    start, end = value.split(":")
                    ranges.append((number(start), number(end)))
            left, right = self.left_path.text(), self.right_path.text()
            mode = self.compare_mode.currentText()
            left_base, right_base = number(self.left_base.text()), number(self.right_base.text())
            self.task.run(
                lambda progress, cancel: compare_files(
                    left,
                    right,
                    mode=mode,
                    left_base=left_base,
                    right_base=right_base,
                    ignore_ranges=ranges,
                    progress=progress,
                    cancel=cancel,
                ),
                self._compared,
            )
        except Exception as exc:
            error(self, exc)

    def _compared(self, report) -> None:
        self.report = report
        data = report.to_dict()
        data["intervals"] = data["intervals"][:1000]
        data["display_interval_limit"] = 1000
        self.compare_output.setPlainText(json.dumps(data, indent=2))

    def export_report(self) -> None:
        try:
            if self.report is None:
                raise ValueError(tr("请先比较文件", "Compare files first"))
            path = choose_output(self, "JSON (*.json);;CSV (*.csv);;Text (*.txt)")
            if path:
                self.report.export(path, overwrite=True)
        except Exception as exc:
            error(self, exc)


class FlashMap(QWidget):
    def __init__(self):
        super().__init__()
        self.layout_model = None
        self.setMinimumHeight(65)
        self.setMaximumHeight(90)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().alternateBase())
        if self.layout_model is None:
            return
        model = self.layout_model
        colors = ["#327ea8", "#337c61", "#8a6c31", "#6e61a5", "#9b5267"]
        for index, part in enumerate(model.partitions):
            left = (part.start - model.base) * self.width() / model.size
            width = part.size * self.width() / model.size
            painter.fillRect(
                int(left),
                5,
                max(1, int(width) - 1),
                self.height() - 10,
                QColor(colors[index % len(colors)]),
            )
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(int(left + 5), 28, part.name)
            painter.drawText(int(left + 5), 48, f"{part.size:,} B")


class FlashPage(QWidget):
    def __init__(self):
        super().__init__()
        self.merge_report = None
        layout = page_layout(
            self,
            tr("Flash 分区管理", "Flash partition manager"),
            tr(
                "使用表格或 JSON 编辑布局。示例地址与擦除粒度需按实际芯片调整；本工具不烧录硬件。",
                "Edit layouts in the table or JSON. Adapt addresses and alignment to your chip.",
            ),
        )
        self.example = QComboBox()
        self.example.addItems(
            [
                "Bootloader + APP",
                "Bootloader + APP + Data",
                "Bootloader + APP A + APP B",
                "Bootloader + BCB + APP A + APP B + Config",
            ]
        )
        row(
            layout,
            self.example,
            button(tr("载入示例", "Load example"), self.load_example),
        )
        row(
            layout,
            button(tr("导入 JSON", "Import JSON"), self.import_layout),
            button(tr("导出 JSON", "Export JSON"), self.export_layout),
            button(tr("验证布局", "Validate"), self.validate),
            button(tr("合并镜像", "Merge image"), self.merge),
            button(tr("导出合并报告", "Export merge report"), self.export_merge_report),
        )
        self.map = FlashMap()
        layout.addWidget(self.map)
        splitter = QSplitter()
        self.layout_editor = FlashLayoutEditor()
        self.config = self.layout_editor.json_editor
        self.output = editor(readonly=True)
        self.output.setMinimumWidth(250)
        splitter.addWidget(self.layout_editor)
        splitter.addWidget(self.output)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([800, 300])
        layout.addWidget(splitter, 1)
        self.task = TaskPanel()
        layout.addWidget(self.task)
        self.validate()

    def save_state(self) -> dict:
        return {"editor": self.layout_editor.save_state()}

    def load_state(self, state: dict) -> None:
        if "editor" in state:
            self.layout_editor.load_state(state["editor"])
        elif isinstance(state.get("configuration"), str):
            self.layout_editor.set_json(state["configuration"])

    def load_example(self) -> None:
        self.layout_editor.load_layout(FlashLayout.example(self.example.currentIndex()))
        self.validate()

    def import_layout(self) -> None:
        path = choose_input(self, "JSON (*.json)")
        if path:
            try:
                if Path(path).stat().st_size > 4 * 1024 * 1024:
                    raise ValueError("Configuration exceeds 4 MiB")
                model = FlashLayout.from_json(
                    Path(path).read_text(encoding="utf-8"), check_files=False
                )
                self.layout_editor.load_layout(model)
                self.validate()
            except Exception as exc:
                error(self, exc)

    def export_layout(self) -> None:
        try:
            model = self.layout_editor.model(check_files=False)
            path = choose_output(self, "JSON (*.json)")
            if path:
                safe_save_text(path, model.to_json())
        except Exception as exc:
            error(self, exc)

    def validate(self) -> None:
        try:
            model = self.layout_editor.model()
            gaps = model.validate()
            self.map.layout_model = model
            self.map.update()
            self.output.setPlainText(
                json.dumps(
                    {
                        "start": hex(model.base),
                        "size": model.size,
                        "unallocated_ranges": [[hex(a), hex(b)] for a, b in gaps],
                        "valid": True,
                    },
                    indent=2,
                )
            )
        except Exception as exc:
            self.map.layout_model = None
            self.map.update()
            self.output.setPlainText(f"{type(exc).__name__}: {exc}")

    def merge(self) -> None:
        try:
            model = self.layout_editor.model()
            if (
                QMessageBox.question(
                    self,
                    tr("确认镜像", "Confirm image"),
                    f"Start: {model.base:#x}\nSize: {model.size:,} bytes\n"
                    "Unallocated fill: 0xFF\nReadback verification: enabled",
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            path = choose_output(self, "Binary (*.bin)")
            if path:
                self.task.run(
                    lambda progress, cancel: merge_image(
                        model, path, overwrite=True, progress=progress, cancel=cancel
                    ),
                    self._merged,
                )
        except Exception as exc:
            error(self, exc)

    def _merged(self, report: dict) -> None:
        self.merge_report = report
        self.output.setPlainText(json.dumps(report, indent=2, ensure_ascii=False))

    def export_merge_report(self) -> None:
        try:
            if self.merge_report is None:
                raise ValueError(tr("请先生成镜像", "Generate an image first"))
            path = choose_output(self, "JSON (*.json)")
            if path:
                safe_save_text(path, json.dumps(self.merge_report, indent=2, ensure_ascii=False))
        except Exception as exc:
            error(self, exc)
