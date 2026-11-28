import pytest

from embedded_toolkit.ui.calculation_pages import ChecksumPage, ConverterPage, RegisterPage


def test_register_page_bits_and_fields(qtbot):
    page = RegisterPage()
    qtbot.addWidget(page)
    page.value.setText("0xFFFFFFFF")
    page.field_value.setText("0")
    page.apply_field()
    assert page.value.text() == "0xFFF0FFFF"
    page.extract_field()
    assert page.field_value.text() == "0x0"
    page.toggle_bit(0)
    assert page.value.text() == "0xFFF0FFFE"
    page.value.setText("invalid")
    page.toggle_bit(0)
    assert "Invalid integer" in page.field_result.text()
    page.width.setCurrentText("64")
    assert len(page.bits) == 64
    page.value.setText("0")
    page.toggle_bit(63)
    assert page.value.text() == "0x8000000000000000"


def test_register_batch_and_templates(qtbot):
    page = RegisterPage()
    qtbot.addWidget(page)
    page.output_format.setCurrentText("pairs")
    page.calculate_expressions()
    assert "0x0220 0x000F0000" in page.output.toPlainText()
    page.originals.setText("0x0220=0xFFFFFFFF")
    page.output_format.setCurrentText("detailed")
    page.calculate_expressions()
    assert "Full register: 0xFFFFFFFF" in page.output.toPlainText()
    page.access.setCurrentText("W1C")
    page.output_format.setCurrentText("c")
    page.calculate_expressions()
    assert "generic" in page.output.toPlainText()
    page.apply_field()
    assert "特殊" in page.field_result.text() or "special" in page.field_result.text()
    page.access.setCurrentText("RW")
    page.value.setText("0xFFFFFFFF")
    page.apply_template()
    assert int(page.value.text(), 0) == 0xFFF0FFFF
    state = page.save_state()
    page.load_state(state)
    assert page.validated_template()[0].name == "MODE"
    page.templates.setPlainText('{"version":2,"fields":[]}')
    page.apply_template()
    assert "version" in page.field_result.text()


def test_checksum_page_standard_and_custom(qtbot):
    page = ChecksumPage()
    qtbot.addWidget(page)
    page.compute()
    assert "CBF43926" in page.output.toPlainText()
    page.algorithm.setCurrentText("Custom CRC")
    page.compute()
    assert "CBF43926" in page.output.toPlainText()
    page.poly.setText("invalid")
    page.compute()
    assert "Invalid integer" in page.output.toPlainText()
    page.algorithm.setCurrentText("MD5")
    page.compute()
    assert "25F9E794323B453885F5181F1B624D0B" in page.output.toPlainText()
    page.source.setCurrentText("HEX")
    page.input.setPlainText("GG")
    page.compute()
    assert "Invalid HEX" in page.output.toPlainText()
    page.algorithm.setCurrentText("Custom CRC")
    page.poly.setText("0x04C11DB7")
    state = page.save_state()
    page.load_state(state)
    assert page.parameters().polynomial == 0x04C11DB7


def test_checksum_file_background(qtbot, tmp_path):
    page = ChecksumPage()
    qtbot.addWidget(page)
    path = tmp_path / "test.bin"
    path.write_bytes(b"x123456789y")
    page.path.setText(str(path))
    page.source.setCurrentText("File")
    page.offset.setText("1")
    page.length.setText("9")
    page.compute()
    qtbot.waitUntil(lambda: not page.task.busy, timeout=5000)
    assert "CBF43926" in page.output.toPlainText()
    page.offset.setText("100")
    page.compute()
    qtbot.waitUntil(lambda: not page.task.busy, timeout=5000)
    assert "exceeds" in page.task.message.text()


def test_converter_all_tabs(qtbot):
    page = ConverterPage()
    qtbot.addWidget(page)
    page.integer.setText("-1")
    page.signed.setChecked(True)
    page.convert_integer()
    assert "0xFFFFFFFF" in page.integer_output.toPlainText()
    page.integer.setText("1<<4")
    page.convert_integer()
    assert "Invalid integer" in page.integer_output.toPlainText()
    page.convert_data()
    assert "48 65 6C 6C 6F" in page.bytes_output.toPlainText()
    page.convert_float()
    assert "00 00 80 3F" in page.float_output.toPlainText()
    page.bit_op.setCurrentText("XOR")
    page.convert_bits()
    assert "0xFF" in page.bit_output.toPlainText()
    page.generate()
    assert "uint8_t" in page.generation_output.toPlainText()
    page.convert_units()
    assert "1.04858e+06 B" == page.unit_result.text()
    page.load_state(page.save_state())


@pytest.mark.parametrize(
    "action,input_attr,output_attr",
    [
        ("convert_data", "bytes_input", "bytes_output"),
        ("convert_float", "float_input", "float_output"),
        ("convert_bits", "bit_left", "bit_output"),
        ("generate", "count", "generation_output"),
        ("convert_units", "unit_value", "unit_result"),
    ],
)
def test_converter_errors_are_visible(qtbot, action, input_attr, output_attr):
    page = ConverterPage()
    qtbot.addWidget(page)
    widget = getattr(page, input_attr)
    if input_attr == "bytes_input":
        page.bytes_source.setCurrentText("HEX")
        widget.setPlainText("invalid")
    else:
        widget.setText("invalid")
    getattr(page, action)()
    output = getattr(page, output_attr)
    value = output.toPlainText() if hasattr(output, "toPlainText") else output.text()
    assert "invalid" in value.lower()
