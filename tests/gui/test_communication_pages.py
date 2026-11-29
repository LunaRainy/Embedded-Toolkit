import datetime as dt

from embedded_toolkit.core.logs import LogRecord
from embedded_toolkit.core.protocol import FrameField, ProtocolConfig
from embedded_toolkit.ui import communication_pages
from embedded_toolkit.ui.communication_pages import LogsPage, ProtocolPage, SerialPage


def test_serial_loopback_page(qtbot):
    page = SerialPage()
    qtbot.addWidget(page)
    page.port.setCurrentText("loop://")
    page.toggle_connection()
    try:
        qtbot.waitUntil(lambda: page.service.connected, timeout=3000)
        page.send_text.setText("hello")
        page.send()
        qtbot.waitUntil(lambda: page.service.rx_bytes == 5, timeout=3000)
        page.poll()
        assert "hello" in page.receive_text.toPlainText()
        page.set_max_lines(1000)
        assert page.receive_text.document().maximumBlockCount() == 1000
        state = page.save_state()
        assert state["baud"] == "115200"
        page.load_state(
            {
                "baud": "9600",
                "commands": [{"name": "test", "text": "ping", "mode": "ASCII", "ending": "LF"}],
            }
        )
        page.load_command()
        assert page.send_text.text() == "ping"
    finally:
        page.shutdown()


def test_protocol_page_manual_live_and_state(qtbot):
    page = ProtocolPage()
    qtbot.addWidget(page)
    page.parse_manual()
    assert "AA 55 02 10 20 31" in page.result.toPlainText()
    page.live.setChecked(True)
    page.feed_data(bytes.fromhex("AA5502102031"))
    assert page.live_frames == 2
    state = page.save_state()
    page.load_state(state)
    assert page.live_frames == 0
    page.hex_input.setText("GG")
    page.parse_manual()
    assert "HEX" in page.status.text()
    page.example.setCurrentIndex(1)
    assert "Modbus" in page.config_text.toPlainText()


def test_protocol_live_failure_is_visible_and_stops_parsing(qtbot, monkeypatch):
    page = ProtocolPage()
    qtbot.addWidget(page)
    page.live.setChecked(True)

    def reject(data):
        raise ValueError("Frame output exceeds resource budget")

    monkeypatch.setattr(page.parser, "feed", reject)
    page.feed_data(b"untrusted stream")
    assert not page.live.isChecked()
    assert "Frame output exceeds resource budget" in page.status.text()
    assert "ValueError" in page.status.text()


def test_protocol_offline_streams_all_frames_with_bounded_preview(qtbot, tmp_path, monkeypatch):
    source = tmp_path / "many.bin"
    source.write_bytes(b"\x01" * 2048)
    page = ProtocolPage()
    qtbot.addWidget(page)
    config = ProtocolConfig(
        header="",
        mode="fixed",
        fixed_length=1,
        checksum="none",
        fields=[FrameField(f"field{i}", 0, 1) for i in range(32)],
        max_length=8,
        max_buffer=16,
    )
    page.config_text.setPlainText(config.to_json())
    monkeypatch.setattr(communication_pages, "choose_input", lambda *args: str(source))
    page.parse_file()
    qtbot.waitUntil(lambda: not page.task.busy, timeout=20000)
    assert "Total frames=2048" in page.status.text()
    assert "1 MiB text budget" in page.status.text()
    assert 0 < page.live_frames < 1000


def test_logs_page_scan_and_delta(qtbot, tmp_path):
    source = tmp_path / "test.log"
    source.write_text("2026-11-29 10:00:00 INFO hello\n2026-11-29 10:00:01 ERROR issue\n")
    page = LogsPage()
    qtbot.addWidget(page)
    page.path = str(source)
    page.load_page(0)
    qtbot.waitUntil(lambda: not page.task.busy, timeout=3000)
    assert page.table.rowCount() == 2
    page.keywords.setText("issue")
    page.scan()
    qtbot.waitUntil(lambda: not page.task.busy, timeout=3000)
    assert page.table.rowCount() == 1
    assert '"matched": 1' in page.statistics.toPlainText()
    page.load_state({"timestamp_pattern": "", "encoding": "utf-8"})
    assert page.save_state()["encoding"] == "utf-8"
    page.level_pattern.setText(r"\[([EW])\]")
    page.level_aliases.setText('{"E":"ERROR","W":"WARN"}')
    assert page.query().level_aliases["E"] == "ERROR"
    state = page.save_state()
    page.load_state(state)
    assert page.level_pattern.text() == r"\[([EW])\]"
    page.show_records(
        [
            LogRecord(0, 1, "first", "INFO", dt.datetime(2026, 1, 1)),
            LogRecord(1, 2, "second", "INFO", dt.datetime(2026, 1, 1, 0, 0, 1)),
        ]
    )
    page.table.setSelectionMode(page.table.SelectionMode.MultiSelection)
    page.table.selectRow(0)
    page.table.selectRow(1)
    page.delta()
    assert "1.000000" in page.status.text()


def test_log_follow_page_partial_rotation_and_shutdown(qtbot, tmp_path):
    source = tmp_path / "follow.log"
    source.write_bytes(b"INFO first\nERROR partial")
    page = LogsPage()
    qtbot.addWidget(page)
    page.tail_timer.stop()
    page.path = str(source)
    page.load_page(0)
    qtbot.waitUntil(lambda: not page.task.busy)
    assert len(page.records) == 2
    assert not page.records[-1].complete
    page.tail.setChecked(True)
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    with source.open("ab") as output:
        output.write(b" continued\n")
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert [record.text for record in page.records] == ["INFO first", "ERROR partial continued"]
    with source.open("ab") as output:
        output.write(b"WARN old partial")
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    source.rename(tmp_path / "rotated.log")
    source.write_bytes(b"INFO replacement\n")
    for _ in range(3):
        page.follow()
        qtbot.waitUntil(lambda: not page.task.busy)
    assert "WARN old partial" in [record.text for record in page.records]
    assert "INFO replacement" in [record.text for record in page.records]
    page.shutdown()
    assert page.follower is None


def test_log_follow_missing_path_gap_and_highlighting(qtbot, tmp_path):
    source = tmp_path / "gap.log"
    source.write_text("INFO needle <tag>\n")
    page = LogsPage()
    qtbot.addWidget(page)
    page.tail_timer.stop()
    page.path = str(source)
    page.keywords.setText("needle,tag")
    page.load_page(0)
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.table.itemDelegateForColumn(3) is page.log_delegate
    assert len(page.log_delegate.formats("INFO needle <tag>")) == 2
    page.tail.setChecked(True)
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    source.rename(tmp_path / "old.log")
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.tail.isChecked()
    source.write_text("ERROR 新日志\n", encoding="utf-16")
    for _ in range(2):
        page.follow()
        qtbot.waitUntil(lambda: not page.task.busy)
    assert page.records[-1].text == "ERROR 新日志"
    page.tail.setChecked(False)
    assert page.follower is None
    page.shutdown()


def test_log_copy_uses_full_model_preview_not_paint_prefix(qtbot, qapp):
    page = LogsPage()
    qtbot.addWidget(page)
    page.tail_timer.stop()
    text = "INFO <literal> " + "x" * 9000 + " visible-in-copy"
    page.show_records([LogRecord(0, len(text), text, "INFO", None, truncated=True)])
    page.table.selectRow(0)
    assert "visible-in-copy" not in page.log_delegate.display_text(text)
    page.table.actions()[0].trigger()
    assert qapp.clipboard().text() == text
    assert "256" in page.status.text()
    page.shutdown()


def test_log_scan_pauses_raw_follow(qtbot, tmp_path):
    source = tmp_path / "scan.log"
    source.write_text("INFO first\nERROR needle\n")
    page = LogsPage()
    qtbot.addWidget(page)
    page.tail_timer.stop()
    page.path = str(source)
    page.tail.setChecked(True)
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.follower is not None
    page.keywords.setText("needle")
    page.scan()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert not page.tail.isChecked()
    assert page.follower is None
    assert [record.text for record in page.records] == ["ERROR needle"]
    page.shutdown()


def test_log_follow_restart_after_finalizing_old_generation(qtbot, tmp_path):
    source = tmp_path / "generation.log"
    source.write_bytes(b"INFO " + b"x" * 200 + b"\nWARN old partial")
    page = LogsPage()
    qtbot.addWidget(page)
    page.tail_timer.stop()
    page.path = str(source)
    page.tail.setChecked(True)
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    source.rename(tmp_path / "old-generation.log")
    source.write_bytes(b"INFO new\n")
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.records[-1].text == "WARN old partial"
    assert not page.records[-1].complete
    assert page.next_offset == 0
    page.tail.setChecked(False)
    page.tail.setChecked(True)
    page.follow()
    qtbot.waitUntil(lambda: not page.task.busy)
    assert page.tail.isChecked()
    assert page.records[-1].text == "INFO new"
    assert "WARN old partial" in [record.text for record in page.records]
    page.shutdown()
