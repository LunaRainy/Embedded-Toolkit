"""Register, checksum and conversion workspaces backed by pure calculations."""

import json
from dataclasses import asdict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from embedded_toolkit.core import checksum as sums
from embedded_toolkit.core import converter, registers
from embedded_toolkit.ui.common import (
    TaskPanel,
    choose_input,
    choose_output,
    editor,
    page_layout,
    safe_save_text,
    tr,
)


def combo(items: list[str] | tuple, default: str | None = None) -> QComboBox:
    result = QComboBox()
    result.addItems([str(item) for item in items])
    if default is not None:
        result.setCurrentText(default)
    return result


def row(*widgets: QWidget) -> QHBoxLayout:
    layout = QHBoxLayout()
    for widget in widgets:
        layout.addWidget(widget)
    return layout


class RegisterPage(QWidget):
    def __init__(self):
        super().__init__()
        layout = page_layout(
            self,
            tr("寄存器编辑", "Register editor"),
            tr(
                "按位编辑、位域提取及保留其他位的读改写计算。",
                "Bit editing, field extraction and read-modify-write calculations.",
            ),
        )
        controls = QFormLayout()
        self.width = combo(registers.WIDTHS, "32")
        self.value = QLineEdit("0x00000000")
        self.value.setObjectName("registerValue")
        controls.addRow(tr("寄存器位宽", "Register width"), self.width)
        controls.addRow(tr("寄存器原始值", "Original register value"), self.value)
        layout.addLayout(controls)
        self.numeric = QLabel()
        self.numeric.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.numeric.setWordWrap(True)
        layout.addWidget(self.numeric)
        self.bits_layout = QGridLayout()
        layout.addLayout(self.bits_layout)
        self.high = QSpinBox()
        self.low = QSpinBox()
        self.high.setRange(0, 63)
        self.low.setRange(0, 63)
        self.high.setValue(19)
        self.low.setValue(16)
        self.field_value = QLineEdit("0xF")
        self.access = combo(registers.ACCESS)
        apply = QPushButton(tr("写入位域", "Apply field"))
        extract = QPushButton(tr("提取位域", "Extract field"))
        apply.clicked.connect(self.apply_field)
        extract.clicked.connect(self.extract_field)
        layout.addLayout(
            row(
                QLabel(tr("高位 H", "High H")),
                self.high,
                QLabel(tr("低位 L", "Low L")),
                self.low,
                self.field_value,
                self.access,
                apply,
                extract,
            )
        )
        self.field_result = QLabel()
        self.field_result.setWordWrap(True)
        layout.addWidget(self.field_result)
        self.tabs = QTabWidget()
        expression_tab = QWidget()
        expression_layout = QVBoxLayout(expression_tab)
        self.expressions = editor("# address<high:low>=value\n0x0220<19:16>=15\n0x0224<3>=1")
        self.expressions.setMaximumHeight(105)
        expression_layout.addWidget(self.expressions)
        self.originals = QLineEdit()
        self.originals.setPlaceholderText(
            tr(
                "可选原始值：0x0220=0xFFFFFFFF, 0x0224=0",
                "Optional originals: 0x0220=0xFFFFFFFF, 0x0224=0",
            )
        )
        self.output_format = combo(("detailed", "pairs", "c"))
        calculate = QPushButton(tr("计算表达式", "Calculate expressions"))
        calculate.setObjectName("calculateRegisters")
        calculate.clicked.connect(self.calculate_expressions)
        expression_layout.addLayout(row(self.originals, self.output_format, calculate))
        self.output = editor(readonly=True)
        expression_layout.addWidget(self.output)
        self.tabs.addTab(expression_tab, tr("批量表达式", "Batch expressions"))
        template_tab = QWidget()
        template_layout = QVBoxLayout(template_tab)
        self.templates = editor(
            json.dumps(
                {
                    "version": 1,
                    "fields": [
                        {
                            "name": "MODE",
                            "high": 19,
                            "low": 16,
                            "default": 0,
                            "access": "RW",
                            "description": "Operating mode",
                        }
                    ],
                },
                indent=2,
            )
        )
        template_layout.addWidget(self.templates)
        load_template = QPushButton(tr("导入 JSON 模板", "Import JSON template"))
        save_template = QPushButton(tr("校验并导出模板", "Validate and export template"))
        apply_template = QPushButton(tr("应用模板默认值", "Apply template defaults"))
        load_template.clicked.connect(self.load_template)
        save_template.clicked.connect(self.save_template)
        apply_template.clicked.connect(self.apply_template)
        template_layout.addLayout(row(load_template, save_template, apply_template))
        self.tabs.addTab(template_tab, tr("位域模板", "Field templates"))
        layout.addWidget(self.tabs, 1)
        self.value.textChanged.connect(self.refresh)
        self.width.currentTextChanged.connect(self.rebuild_bits)
        self.bits: list[QPushButton] = []
        self.rebuild_bits()
        self.calculate_expressions()

    def rebuild_bits(self) -> None:
        for button in self.bits:
            self.bits_layout.removeWidget(button)
            button.deleteLater()
        self.bits = []
        width = int(self.width.currentText())
        self.high.setMaximum(width - 1)
        self.low.setMaximum(width - 1)
        for index, bit in enumerate(range(width - 1, -1, -1)):
            button = QPushButton(f"{bit}\n0")
            button.setCheckable(True)
            button.setMinimumWidth(30)
            button.setObjectName(f"bit{bit}")
            button.clicked.connect(lambda checked=False, b=bit: self.toggle_bit(b))
            self.bits_layout.addWidget(button, index // 16, index % 16)
            self.bits.append(button)
        self.refresh()

    def refresh(self) -> None:
        try:
            value = registers.parse_int(self.value.text())
            width = int(self.width.currentText())
            view = converter.integer_view(value, width)
            self.numeric.setText(
                f"BIN {view['BIN']}\nOCT {view['OCT']}   DEC {view['DEC']}   HEX {view['HEX']}"
            )
            for index, button in enumerate(self.bits):
                bit = width - index - 1
                state = bool(value & (1 << bit))
                button.setChecked(state)
                button.setText(f"{bit}\n{int(state)}")
        except (ValueError, OverflowError) as exc:
            self.numeric.setText(str(exc))

    def toggle_bit(self, bit: int) -> None:
        try:
            value = registers.parse_int(self.value.text())
            width = int(self.width.currentText())
            registers.validate_value(value, width)
            self.value.setText(f"0x{value ^ (1 << bit):0{width // 4}X}")
        except ValueError as exc:
            self.field_result.setText(str(exc))

    def apply_field(self) -> None:
        try:
            if self.access.currentText() != "RW":
                raise ValueError(
                    tr(
                        "特殊访问属性禁止通用读改写；请查阅芯片手册。",
                        "Generic read-modify-write is disabled for special access attributes; "
                        "consult the hardware manual.",
                    )
                )
            width = int(self.width.currentText())
            high, low = self.high.value(), self.low.value()
            value = registers.parse_int(self.field_value.text())
            result = registers.update_field(
                registers.parse_int(self.value.text()), value, high, low, width
            )
            self.value.setText(f"0x{result:0{width // 4}X}")
            self.field_result.setText(
                f"Mask = 0x{registers.field_mask(high, low, width):0{width // 4}X}; "
                f"field encoding = 0x{value << low:0{width // 4}X}"
            )
        except ValueError as exc:
            self.field_result.setText(str(exc))

    def extract_field(self) -> None:
        try:
            value = registers.extract_field(
                registers.parse_int(self.value.text()),
                self.high.value(),
                self.low.value(),
                int(self.width.currentText()),
            )
            self.field_value.setText(hex(value))
            self.field_result.setText(f"Extracted = {value} (0x{value:X})")
        except ValueError as exc:
            self.field_result.setText(str(exc))

    def calculate_expressions(self) -> None:
        try:
            originals = {}
            if self.originals.text().strip():
                for pair in self.originals.text().split(","):
                    address, value = pair.split("=")
                    originals[registers.parse_int(address)] = registers.parse_int(value)
            width = int(self.width.currentText())
            writes = registers.parse_expressions(
                self.expressions.toPlainText(), width, originals, self.access.currentText()
            )
            result = registers.render_writes(writes, width, self.output_format.currentText())
            if self.output_format.currentText() == "pairs":
                result = (
                    tr(
                        "# 以下数值为字段编码，不代表完整寄存器值。\n",
                        "# These values are field encodings, not full register values.\n",
                    )
                    + result
                )
            self.output.setPlainText(result)
        except (ValueError, TypeError) as exc:
            self.output.setPlainText(str(exc))

    def validated_template(self) -> list[registers.RegisterField]:
        content = json.loads(self.templates.toPlainText())
        if content.get("version") != 1:
            raise ValueError("Unsupported register template version")
        fields = [registers.RegisterField(**field) for field in content["fields"]]
        combined = 0
        for field in fields:
            field.validate(int(self.width.currentText()))
            mask = registers.field_mask(field.high, field.low, int(self.width.currentText()))
            if combined & mask:
                raise ValueError(f"Overlapping template field: {field.name}")
            combined |= mask
        return fields

    def load_template(self) -> None:
        from pathlib import Path

        if path := choose_input(self, "JSON (*.json)"):
            try:
                if Path(path).stat().st_size > 1_000_000:
                    raise ValueError("Template exceeds 1 MB limit")
                self.templates.setPlainText(Path(path).read_text(encoding="utf-8"))
                self.validated_template()
                self.field_result.setText(tr("模板已加载并验证", "Template loaded and validated"))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.field_result.setText(str(exc))

    def save_template(self) -> None:
        try:
            fields = self.validated_template()
            if path := choose_output(self, "JSON (*.json)"):
                safe_save_text(
                    path,
                    json.dumps(
                        {"version": 1, "fields": [asdict(field) for field in fields]},
                        ensure_ascii=False,
                        indent=2,
                    ),
                )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.field_result.setText(str(exc))

    def apply_template(self) -> None:
        try:
            fields = self.validated_template()
            result = registers.parse_int(self.value.text())
            width = int(self.width.currentText())
            for field in fields:
                if field.access != "RW":
                    raise ValueError(
                        f"{field.name}: {field.access} requires hardware-specific handling"
                    )
                result = registers.update_field(result, field.default, field.high, field.low, width)
            self.value.setText(hex(result))
            self.field_result.setText(tr("已应用模板默认值", "Template defaults applied"))
        except (ValueError, KeyError, TypeError) as exc:
            self.field_result.setText(str(exc))

    def save_state(self) -> dict:
        return {
            "width": self.width.currentText(),
            "templates": self.templates.toPlainText(),
            "format": self.output_format.currentText(),
        }

    def load_state(self, state: dict) -> None:
        self.width.setCurrentText(str(state.get("width", "32")))
        self.output_format.setCurrentText(str(state.get("format", "detailed")))
        if isinstance(state.get("templates"), str):
            self.templates.setPlainText(state["templates"])


class ChecksumPage(QWidget):
    def __init__(self):
        super().__init__()
        layout = page_layout(
            self,
            tr("CRC 与校验计算", "CRC and checksums"),
            tr(
                "文件按块计算，支持任意 CRC 参数。文件偏移和长度使用字节单位。",
                "Streaming file calculations and custom CRC parameters. "
                "Offsets and lengths are in bytes.",
            ),
        )
        form = QFormLayout()
        self.algorithm = combo((*sums.ALL_ALGORITHMS, "Custom CRC"), "CRC-32/ISO-HDLC")
        self.source = combo(("UTF-8", "ASCII", "HEX", "Text", "File"))
        self.encoding = QLineEdit("utf-8")
        self.input = editor("123456789")
        self.input.setMaximumHeight(110)
        self.path = QLineEdit()
        browse = QPushButton(tr("选择文件", "Choose file"))
        browse.clicked.connect(self.browse)
        self.offset = QLineEdit("0")
        self.length = QLineEdit()
        self.length.setPlaceholderText(tr("留空至文件尾", "Blank means to EOF"))
        form.addRow(tr("算法", "Algorithm"), self.algorithm)
        form.addRow(tr("数据源", "Data source"), self.source)
        form.addRow(tr("文本编码", "Text encoding"), self.encoding)
        form.addRow(tr("输入", "Input"), self.input)
        form.addRow(tr("文件", "File"), row(self.path, browse))
        form.addRow(tr("偏移 / 长度", "Offset / length"), row(self.offset, self.length))
        layout.addLayout(form)
        self.custom = QGroupBox(
            tr(
                "CRC 参数（Polynomial 不含最高项）",
                "CRC parameters (polynomial omits leading term)",
            )
        )
        custom_form = QFormLayout(self.custom)
        self.crc_width = QSpinBox()
        self.crc_width.setRange(1, 64)
        self.crc_width.setValue(32)
        self.poly = QLineEdit("0x04C11DB7")
        self.init = QLineEdit("0xFFFFFFFF")
        self.xorout = QLineEdit("0xFFFFFFFF")
        self.refin = QCheckBox("RefIn")
        self.refout = QCheckBox("RefOut")
        self.refin.setChecked(True)
        self.refout.setChecked(True)
        custom_form.addRow("Width / Polynomial", row(self.crc_width, self.poly))
        custom_form.addRow("Init / XorOut", row(self.init, self.xorout))
        custom_form.addRow(row(self.refin, self.refout))
        layout.addWidget(self.custom)
        self.algorithm.currentTextChanged.connect(self.algorithm_changed)
        self.calculate = QPushButton(tr("计算校验值", "Calculate checksum"))
        self.calculate.setObjectName("calculateChecksum")
        self.calculate.clicked.connect(self.compute)
        layout.addWidget(self.calculate)
        self.output = editor(readonly=True)
        layout.addWidget(self.output, 1)
        self.task = TaskPanel()
        layout.addWidget(self.task)
        self.algorithm_changed()

    def browse(self) -> None:
        if path := choose_input(self):
            self.path.setText(path)
            self.source.setCurrentText("File")

    def algorithm_changed(self) -> None:
        name = self.algorithm.currentText()
        self.custom.setEnabled(name == "Custom CRC")
        if name in sums.ALGORITHMS:
            p = sums.ALGORITHMS[name]
            self.crc_width.setValue(p.width)
            self.poly.setText(hex(p.polynomial))
            self.init.setText(hex(p.init))
            self.xorout.setText(hex(p.xorout))
            self.refin.setChecked(p.refin)
            self.refout.setChecked(p.refout)

    def parameters(self) -> sums.CRCParameters | None:
        if self.algorithm.currentText() != "Custom CRC":
            return sums.ALGORITHMS.get(self.algorithm.currentText())
        p = sums.CRCParameters(
            self.crc_width.value(),
            registers.parse_int(self.poly.text()),
            registers.parse_int(self.init.text()),
            self.refin.isChecked(),
            self.refout.isChecked(),
            registers.parse_int(self.xorout.text()),
        )
        p.validate()
        return p

    def compute(self) -> None:
        try:
            algorithm = self.algorithm.currentText()
            parameters = self.parameters()
            if self.source.currentText() == "File":
                path = self.path.text()
                offset = registers.parse_int(self.offset.text())
                length = (
                    registers.parse_int(self.length.text()) if self.length.text().strip() else None
                )
                self.task.run(
                    lambda progress, cancel: sums.checksum_file(
                        path, algorithm, offset, length, parameters, cancel, progress
                    ),
                    lambda result: self.show_result(result, algorithm, parameters),
                )
            else:
                data = converter.decode_data(
                    self.input.toPlainText(), self.source.currentText(), self.encoding.text()
                )
                self.show_result(sums.checksum(data, algorithm, parameters), algorithm, parameters)
        except (ValueError, LookupError, OSError) as exc:
            self.output.setPlainText(str(exc))

    def show_result(
        self, result: str, algorithm: str, parameters: sums.CRCParameters | None
    ) -> None:
        raw = bytes.fromhex(result.zfill((len(result) + 1) // 2 * 2))
        parameter_text = (
            json.dumps(asdict(parameters), indent=2)
            if parameters is not None
            else tr(
                "标准算法；SUM16 对所有字节累加后取低 16 位。",
                "Standard algorithm; SUM16 sums all bytes modulo 65536.",
            )
        )
        self.output.setPlainText(
            f"{algorithm}\nResult: 0x{result}\n"
            f"Big-endian bytes:    {raw.hex(' ').upper()}\n"
            f"Little-endian bytes: {raw[::-1].hex(' ').upper()}\n\n{parameter_text}"
        )

    def save_state(self) -> dict:
        return {
            "algorithm": self.algorithm.currentText(),
            "width": self.crc_width.value(),
            "poly": self.poly.text(),
            "init": self.init.text(),
            "xorout": self.xorout.text(),
            "refin": self.refin.isChecked(),
            "refout": self.refout.isChecked(),
        }

    def load_state(self, state: dict) -> None:
        self.algorithm.setCurrentText(str(state.get("algorithm", "CRC-32/ISO-HDLC")))
        if self.algorithm.currentText() == "Custom CRC":
            self.crc_width.setValue(int(state.get("width", 32)))
            self.poly.setText(str(state.get("poly", "0x04C11DB7")))
            self.init.setText(str(state.get("init", "0xFFFFFFFF")))
            self.xorout.setText(str(state.get("xorout", "0xFFFFFFFF")))
            self.refin.setChecked(bool(state.get("refin", True)))
            self.refout.setChecked(bool(state.get("refout", True)))


class ConverterPage(QWidget):
    def __init__(self):
        super().__init__()
        layout = page_layout(
            self,
            tr("数据与进制转换", "Data conversion"),
            tr(
                "明确位宽、符号和字节序；超出范围的数值会被拒绝。",
                "Explicit width, signedness and byte order; overflowing values are rejected.",
            ),
        )
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        integer_tab = QWidget()
        integer_layout = QFormLayout(integer_tab)
        self.integer = QLineEdit("0x12345678")
        self.integer.setObjectName("converterInteger")
        self.width = combo((8, 16, 32, 64), "32")
        self.signed = QCheckBox(tr("有符号输入", "Signed input"))
        self.byteorder = combo(("little", "big"))
        self.integer_output = editor(readonly=True)
        self.integer_button = QPushButton(tr("转换整数", "Convert integer"))
        self.integer_button.clicked.connect(self.convert_integer)
        integer_layout.addRow(
            tr("输入（可带 0b/0o/0x）", "Input (0b/0o/0x supported)"), self.integer
        )
        integer_layout.addRow(
            tr("位宽 / 符号 / 字节序", "Width / signedness / byte order"),
            row(self.width, self.signed, self.byteorder),
        )
        integer_layout.addRow(self.integer_button)
        integer_layout.addRow(self.integer_output)
        self.tabs.addTab(integer_tab, tr("整数", "Integers"))
        bytes_tab = QWidget()
        bytes_layout = QFormLayout(bytes_tab)
        self.bytes_input = editor("Hello")
        self.bytes_source = combo(("UTF-8", "ASCII", "HEX", "Base64", "Text"))
        self.bytes_target = combo(("HEX", "UTF-8", "ASCII", "Base64", "C", "Python", "Text"))
        self.encoding = QLineEdit("utf-8")
        self.bytes_output = editor(readonly=True)
        self.bytes_button = QPushButton(tr("转换数据", "Convert data"))
        self.bytes_button.clicked.connect(self.convert_data)
        bytes_layout.addRow(
            tr("来源 / 目标", "Source / target"), row(self.bytes_source, self.bytes_target)
        )
        bytes_layout.addRow(tr("自定义文本编码", "Custom text encoding"), self.encoding)
        bytes_layout.addRow(self.bytes_input)
        bytes_layout.addRow(self.bytes_button)
        bytes_layout.addRow(self.bytes_output)
        self.tabs.addTab(bytes_tab, tr("文本与字节", "Text and bytes"))
        float_tab = QWidget()
        float_layout = QFormLayout(float_tab)
        self.float_input = QLineEdit("1.0")
        self.float_width = combo((32, 64))
        self.float_order = combo(("little", "big"))
        self.float_hex = QCheckBox(tr("从 HEX 字节解析", "Parse HEX bytes"))
        float_button = QPushButton(tr("转换 IEEE 754", "Convert IEEE 754"))
        float_button.clicked.connect(self.convert_float)
        self.float_output = editor(readonly=True)
        float_layout.addRow(tr("输入", "Input"), self.float_input)
        float_layout.addRow(
            tr("精度 / 字节序", "Precision / byte order"),
            row(self.float_width, self.float_order, self.float_hex),
        )
        float_layout.addRow(float_button)
        float_layout.addRow(self.float_output)
        self.tabs.addTab(float_tab, "IEEE 754")
        bit_tab = QWidget()
        bit_layout = QFormLayout(bit_tab)
        self.bit_left = QLineEdit("0x55")
        self.bit_right = QLineEdit("0xAA")
        self.bit_op = combo(("AND", "OR", "XOR", "NOT", "SHL", "SHR"))
        self.bit_width = combo((8, 16, 32, 64), "8")
        self.bit_output = editor(readonly=True)
        bit_button = QPushButton(tr("计算位运算", "Calculate bit operation"))
        bit_button.clicked.connect(self.convert_bits)
        bit_layout.addRow("A / operation / B", row(self.bit_left, self.bit_op, self.bit_right))
        bit_layout.addRow(tr("无符号位宽", "Unsigned width"), self.bit_width)
        bit_layout.addRow(bit_button)
        bit_layout.addRow(self.bit_output)
        self.tabs.addTab(bit_tab, tr("位运算", "Bit operations"))
        generation_tab = QWidget()
        generation_layout = QFormLayout(generation_tab)
        self.start = QLineEdit("0")
        self.step = QLineEdit("1")
        self.count = QLineEdit("16")
        self.generation_output = editor(readonly=True)
        generation_button = QPushButton(tr("生成字节数组", "Generate byte array"))
        generation_button.clicked.connect(self.generate)
        self.unit_value = QLineEdit("1")
        self.unit_source = combo(tuple(converter.UNITS), "MiB")
        self.unit_target = combo(tuple(converter.UNITS), "B")
        self.unit_result = QLabel()
        unit_button = QPushButton(tr("转换单位", "Convert units"))
        unit_button.clicked.connect(self.convert_units)
        generation_layout.addRow(
            tr("起始 / 步长 / 数量", "Start / step / count"), row(self.start, self.step, self.count)
        )
        generation_layout.addRow(generation_button)
        generation_layout.addRow(self.generation_output)
        generation_layout.addRow(
            tr("存储单位", "Storage units"),
            row(self.unit_value, self.unit_source, self.unit_target, unit_button),
        )
        generation_layout.addRow(self.unit_result)
        self.tabs.addTab(generation_tab, tr("数组与单位", "Arrays and units"))
        self.convert_integer()

    def convert_integer(self) -> None:
        try:
            result = converter.integer_view(
                registers.parse_int(self.integer.text()),
                int(self.width.currentText()),
                self.signed.isChecked(),
                self.byteorder.currentText(),
            )
            self.integer_output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
        except ValueError as exc:
            self.integer_output.setPlainText(str(exc))

    def convert_data(self) -> None:
        try:
            data = converter.decode_data(
                self.bytes_input.toPlainText(),
                self.bytes_source.currentText(),
                self.encoding.text(),
            )
            output = converter.encode_data(
                data, self.bytes_target.currentText(), self.encoding.text()
            )
            self.bytes_output.setPlainText(f"Length: {len(data)} bytes\n{output}")
        except (ValueError, LookupError) as exc:
            self.bytes_output.setPlainText(str(exc))

    def convert_float(self) -> None:
        try:
            result = converter.float_view(
                self.float_input.text(),
                int(self.float_width.currentText()),
                self.float_order.currentText(),
                self.float_hex.isChecked(),
            )
            self.float_output.setPlainText(json.dumps(result, indent=2))
        except ValueError as exc:
            self.float_output.setPlainText(str(exc))

    def convert_bits(self) -> None:
        try:
            width = int(self.bit_width.currentText())
            result = converter.bit_operation(
                registers.parse_int(self.bit_left.text()),
                self.bit_op.currentText(),
                registers.parse_int(self.bit_right.text()),
                width,
            )
            self.bit_output.setPlainText(
                json.dumps(converter.integer_view(result, width), indent=2)
            )
        except ValueError as exc:
            self.bit_output.setPlainText(str(exc))

    def generate(self) -> None:
        try:
            data = converter.generate_bytes(
                registers.parse_int(self.start.text()),
                registers.parse_int(self.step.text()),
                registers.parse_int(self.count.text()),
            )
            self.generation_output.setPlainText(
                converter.encode_data(data, "C") + "\n\n" + converter.encode_data(data, "Python")
            )
        except ValueError as exc:
            self.generation_output.setPlainText(str(exc))

    def convert_units(self) -> None:
        try:
            value = converter.storage_units(
                self.unit_value.text(),
                self.unit_source.currentText(),
                self.unit_target.currentText(),
            )
            self.unit_result.setText(f"{value:g} {self.unit_target.currentText()}")
        except ValueError as exc:
            self.unit_result.setText(str(exc))

    def save_state(self) -> dict:
        return {
            "width": self.width.currentText(),
            "signed": self.signed.isChecked(),
            "byteorder": self.byteorder.currentText(),
        }

    def load_state(self, state: dict) -> None:
        self.width.setCurrentText(str(state.get("width", "32")))
        self.signed.setChecked(bool(state.get("signed", False)))
        self.byteorder.setCurrentText(str(state.get("byteorder", "little")))
