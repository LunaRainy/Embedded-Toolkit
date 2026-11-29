"""Serial, protocol and log workspaces; computation lives in Qt-free modules."""

import codecs
import datetime as dt
import json
import threading
from collections import deque
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QKeySequence, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QWidget,
)

from embedded_toolkit.core.files import CancelledError, parse_hex
from embedded_toolkit.core.log_follow import LogFollower
from embedded_toolkit.core.logs import (
    LogQuery,
    detect_encoding,
    read_page,
    scan_logs,
    timestamp_delta,
)
from embedded_toolkit.core.protocol import ProtocolConfig, StreamParser
from embedded_toolkit.services.serial_service import (
    SerialConfig,
    SerialService,
    encode_send,
    scan_ports,
)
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
from embedded_toolkit.ui.log_views import LogHighlightDelegate


def combo(items: list[str], current: str | None = None, editable: bool = False) -> QComboBox:
    widget = QComboBox()
    widget.setEditable(editable)
    widget.addItems(items)
    if current is not None:
        widget.setCurrentText(current)
    return widget


class SerialPage(QWidget):
    received = Signal(bytes)

    def __init__(self):
        super().__init__()
        self.service: SerialService | None = None
        self._last_error = ""
        self._receive_lock = threading.Lock()
        self._live_pending: deque[bytes] = deque()
        self._live_bytes = 0
        self._live_dropped = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.max_lines = 100000
        layout = page_layout(
            self,
            tr("串口调试", "Serial terminal"),
            tr(
                "本地设备通信；loop:// 为明确的回环测试端口。",
                "Local devices; loop:// is an explicit loopback test port.",
            ),
        )
        config = QHBoxLayout()
        self.port = combo(["loop://"], editable=True)
        self.port.setMinimumWidth(170)
        refresh = QPushButton(tr("刷新", "Refresh"))
        refresh.clicked.connect(self.refresh_ports)
        self.baud = combo(
            [
                "9600",
                "19200",
                "38400",
                "57600",
                "115200",
                "230400",
                "460800",
                "921600",
                "1000000",
                "2000000",
            ],
            "115200",
            True,
        )
        self.bits = combo(["5", "6", "7", "8"], "8")
        self.parity = combo(["N", "O", "E", "M", "S"])
        self.stops = combo(["1", "1.5", "2"])
        for label, control in [
            (tr("串口", "Port"), self.port),
            (tr("波特率", "Baud"), self.baud),
        ]:
            config.addWidget(QLabel(label))
            config.addWidget(control)
        config.addWidget(refresh)
        self.connect_button = QPushButton(tr("连接", "Connect"))
        self.connect_button.clicked.connect(self.toggle_connection)
        config.addWidget(self.connect_button)
        layout.addLayout(config)
        options = QHBoxLayout()
        self.rtscts = QCheckBox("RTS/CTS")
        self.xonxoff = QCheckBox("XON/XOFF")
        self.dtr = QCheckBox("DTR")
        self.rts = QCheckBox("RTS")
        self.dtr.setChecked(True)
        self.rts.setChecked(True)
        self.dtr.toggled.connect(self.change_lines)
        self.rts.toggled.connect(self.change_lines)
        framing = QHBoxLayout()
        for label, control in [
            (tr("数据位", "Bits"), self.bits),
            (tr("校验", "Parity"), self.parity),
            (tr("停止位", "Stops"), self.stops),
        ]:
            framing.addWidget(QLabel(label))
            framing.addWidget(control)
        for widget in (self.rtscts, self.xonxoff, self.dtr, self.rts):
            framing.addWidget(widget)
        framing.addStretch()
        layout.addLayout(framing)
        self.reconnect = QCheckBox(tr("自动重连", "Reconnect"))
        self.pause = QCheckBox(tr("暂停显示", "Pause display"))
        self.scroll = QCheckBox(tr("自动滚动", "Auto scroll"))
        self.scroll.setChecked(True)
        self.receive_mode = combo(["UTF-8", "ASCII", "HEX"])
        self.encoding = QLineEdit("utf-8")
        self.encoding.setMaximumWidth(100)
        self.receive_mode.currentTextChanged.connect(self.reset_decoder)
        self.encoding.editingFinished.connect(self.reset_decoder)
        for widget in [
            self.reconnect,
            self.pause,
            self.scroll,
            self.receive_mode,
            self.encoding,
        ]:
            options.addWidget(widget)
        layout.addLayout(options)
        self.receive_text = editor(readonly=True)
        self.receive_text.document().setMaximumBlockCount(self.max_lines)
        layout.addWidget(self.receive_text, 1)
        controls = QHBoxLayout()
        clear = QPushButton(tr("清空显示", "Clear display"))
        clear.clicked.connect(self.receive_text.clear)
        export = QPushButton(tr("导出显示", "Export display"))
        export.clicked.connect(self.export_display)
        self.record = QPushButton(tr("记录原始 RX", "Record raw RX"))
        self.record.clicked.connect(self.toggle_recording)
        self.recording = False
        self.statistics = QLabel("TX 0 B / RX 0 B")
        controls.addWidget(clear)
        controls.addWidget(export)
        controls.addWidget(self.record)
        controls.addWidget(self.statistics, 1)
        layout.addLayout(controls)
        send = QHBoxLayout()
        self.send_mode = combo(["UTF-8", "ASCII", "HEX"])
        self.ending = combo(["", "CR", "LF", "CRLF"])
        self.send_text = QLineEdit()
        self.send_text.setPlaceholderText(tr("输入要发送的数据", "Transmit data"))
        self.send_text.returnPressed.connect(self.send)
        send_button = QPushButton(tr("发送", "Send"))
        send_button.clicked.connect(self.send)
        file_button = QPushButton(tr("发送文件", "Send file"))
        file_button.clicked.connect(self.send_file)
        cancel_file = QPushButton(tr("取消文件", "Cancel file"))
        cancel_file.clicked.connect(self.cancel_file)
        self.cyclic = QCheckBox(tr("循环", "Repeat"))
        self.period = QSpinBox()
        self.period.setRange(10, 600000)
        self.period.setValue(1000)
        self.period.setSuffix(" ms")
        self.cyclic.toggled.connect(self.set_cyclic)
        self.period.valueChanged.connect(self.update_interval)
        for widget in [
            self.send_mode,
            self.ending,
            self.send_text,
            send_button,
        ]:
            send.addWidget(widget)
        layout.addLayout(send)
        transfer = QHBoxLayout()
        for widget in (file_button, cancel_file, self.cyclic, self.period):
            transfer.addWidget(widget)
        transfer.addStretch()
        layout.addLayout(transfer)
        favorites = QHBoxLayout()
        self.commands = combo([])
        self.commands.setMinimumWidth(160)
        self.command_data: list[dict] = []
        for text, handler in [
            (tr("收藏当前", "Save command"), self.add_command),
            (tr("载入", "Load"), self.load_command),
            (tr("编辑", "Edit"), self.edit_command),
            (tr("上移", "Move up"), self.move_command),
            (tr("删除", "Remove"), self.remove_command),
        ]:
            button = QPushButton(text)
            button.clicked.connect(handler)
            favorites.addWidget(button)
        favorites.insertWidget(0, self.commands)
        favorites.addStretch()
        layout.addLayout(favorites)
        self.status = QLabel(tr("未连接", "Disconnected"))
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.send_timer = QTimer(self)
        self.send_timer.timeout.connect(self.send)
        self.refresh_ports()

    @property
    def is_connected(self) -> bool:
        return self.service is not None and self.service.running

    def set_max_lines(self, limit: int) -> None:
        self.max_lines = limit
        self.receive_text.document().setMaximumBlockCount(limit)

    def reset_decoder(self) -> None:
        try:
            encoding = (
                "ascii" if self.receive_mode.currentText() == "ASCII" else self.encoding.text()
            )
            self._decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        except LookupError as exc:
            self.status.setText(str(exc))

    def refresh_ports(self) -> None:
        current = self.port.currentText()
        self.port.clear()
        for item in scan_ports():
            self.port.addItem(item["port"])
            self.port.setItemData(
                self.port.count() - 1,
                f"{item['description']} VID={item['vid']} PID={item['pid']}",
                3,
            )
        self.port.addItem("loop://")
        self.port.setCurrentText(current)

    def toggle_connection(self) -> None:
        try:
            if self.service and self.service.running:
                self.shutdown()
                return
            config = SerialConfig(
                self.port.currentText(),
                int(self.baud.currentText()),
                int(self.bits.currentText()),
                float(self.stops.currentText()),
                self.parity.currentText(),
                self.rtscts.isChecked(),
                self.xonxoff.isChecked(),
                self.dtr.isChecked(),
                self.rts.isChecked(),
                self.reconnect.isChecked(),
                self.max_lines,
            )
            with self._receive_lock:
                self._live_pending.clear()
                self._live_bytes = 0
                self._live_dropped = 0
            self.service = SerialService(config, self._queue_received)
            self.service.start()
            self._last_error = ""
            self.connect_button.setText(tr("断开", "Disconnect"))
        except Exception as exc:
            self.status.setText(str(exc))

    def change_lines(self) -> None:
        if self.service and self.service.connected:
            try:
                self.service.set_lines(self.dtr.isChecked(), self.rts.isChecked())
            except Exception as exc:
                self.status.setText(str(exc))

    def send(self) -> None:
        try:
            if self.service is None:
                raise RuntimeError(tr("请先连接串口", "Connect a serial port first"))
            self.service.send(
                encode_send(
                    self.send_text.text(),
                    self.send_mode.currentText(),
                    self.encoding.text(),
                    self.ending.currentText(),
                )
            )
        except Exception as exc:
            self.cyclic.setChecked(False)
            self.status.setText(str(exc))

    def send_file(self) -> None:
        path = choose_input(self)
        if path:
            try:
                if self.service is None:
                    raise RuntimeError("Connect a serial port first")
                self.service.send_file(path)
            except Exception as exc:
                error(self, exc)

    def cancel_file(self) -> None:
        if self.service:
            self.service.cancel_file()

    def _queue_received(self, data: bytes) -> None:
        # Batch GUI delivery to avoid an unbounded Qt queued-signal backlog.
        with self._receive_lock:
            self._live_pending.append(data)
            self._live_bytes += len(data)
            while self._live_bytes > 2 * 1024 * 1024:
                count = len(self._live_pending.popleft())
                self._live_bytes -= count
                self._live_dropped += count

    def set_cyclic(self, enabled: bool) -> None:
        if enabled:
            self.send_timer.start(self.period.value())
        else:
            self.send_timer.stop()

    def update_interval(self) -> None:
        self.send_timer.setInterval(self.period.value())

    def toggle_recording(self) -> None:
        try:
            if self.service is None or not self.service.connected:
                raise RuntimeError("Connect a serial port before recording")
            if self.recording:
                self.service.stop_recording()
            else:
                path = choose_output(self)
                if not path:
                    return
                self.service.start_recording(path)
            self.recording = not self.recording
            self.record.setText(
                tr("停止记录", "Stop recording")
                if self.recording
                else tr("记录原始 RX", "Record raw RX")
            )
        except Exception as exc:
            error(self, exc)

    def export_display(self) -> None:
        path = choose_output(self)
        if path:
            try:
                safe_save_text(path, self.receive_text.toPlainText())
            except Exception as exc:
                error(self, exc)

    def poll(self) -> None:
        if self.service is None:
            return
        batch = []
        batch_size = 0
        with self._receive_lock:
            while self._live_pending and batch_size < 65536:
                block = self._live_pending.popleft()
                batch.append(block)
                batch_size += len(block)
                self._live_bytes -= len(block)
        if batch:
            self.received.emit(b"".join(batch))
        records = self.service.drain(limit=256, max_bytes=32768)
        if not self.pause.isChecked() and records:
            bar = self.receive_text.verticalScrollBar()
            position = bar.value()
            cursor = QTextCursor(self.receive_text.document())
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.beginEditBlock()
            for record in records:
                stamp = dt.datetime.fromtimestamp(record.timestamp).strftime("%H:%M:%S.%f")[:-3]
                if self.receive_mode.currentText() == "HEX":
                    content = record.data[:4096].hex(" ").upper()
                elif record.direction == "RX":
                    content = self._decoder.decode(record.data)
                else:
                    codec = (
                        "ascii"
                        if self.receive_mode.currentText() == "ASCII"
                        else self.encoding.text()
                    )
                    try:
                        content = record.data.decode(codec, errors="replace")
                    except LookupError:
                        content = record.data[:4096].hex(" ")
                content = content[:8192]
                if len(record.data) > 4096:
                    content += " [display preview; raw recording retains full RX]"
                fmt = QTextCharFormat()
                fmt.setForeground(QColor("#2789c7" if record.direction == "TX" else "#37a378"))
                cursor.insertText(f"[{stamp}] {record.direction} {content}\n", fmt)
            cursor.endEditBlock()
            if self.scroll.isChecked():
                bar.setValue(bar.maximum())
            else:
                bar.setValue(position)
        stats = self.service.stats
        self.statistics.setText(
            f"TX {stats['tx_bytes']} B ({stats['tx_rate']:.0f} B/s) · "
            f"RX {stats['rx_bytes']} B ({stats['rx_rate']:.0f} B/s) · "
            f"evicted {stats['evicted_records']}"
        )
        if self.service.last_error:
            self.status.setText(self.service.last_error)
        else:
            self.status.setText(
                tr("已连接", "Connected")
                if self.service.connected
                else tr("连接中 / 未连接", "Connecting / disconnected")
            )
        if self.service.file_size:
            self.status.setText(
                self.status.text() + f" · file {self.service.file_sent}/{self.service.file_size} B"
            )
        if self._live_dropped:
            self.status.setText(
                self.status.text()
                + f" · WARNING live consumer backlog dropped {self._live_dropped} B"
            )
        if not self.service.running:
            self.connect_button.setText(tr("连接", "Connect"))
            self.cyclic.setChecked(False)

    def add_command(self) -> None:
        name, ok = QInputDialog.getText(self, tr("收藏指令", "Save command"), tr("名称", "Name"))
        if ok and name:
            self.command_data.append(
                {
                    "name": name,
                    "text": self.send_text.text(),
                    "mode": self.send_mode.currentText(),
                    "ending": self.ending.currentText(),
                }
            )
            self.commands.addItem(name)
            self.commands.setCurrentIndex(len(self.command_data) - 1)

    def load_command(self) -> None:
        index = self.commands.currentIndex()
        if index >= 0:
            item = self.command_data[index]
            self.send_text.setText(item["text"])
            self.send_mode.setCurrentText(item["mode"])
            self.ending.setCurrentText(item["ending"])

    def edit_command(self) -> None:
        index = self.commands.currentIndex()
        if index < 0:
            return
        name, ok = QInputDialog.getText(
            self,
            tr("编辑名称", "Edit name"),
            tr("名称", "Name"),
            text=self.command_data[index]["name"],
        )
        if not ok or not name:
            return
        text, ok = QInputDialog.getText(
            self,
            tr("编辑内容", "Edit command"),
            tr("数据", "Data"),
            text=self.command_data[index]["text"],
        )
        if ok:
            self.command_data[index].update(name=name, text=text)
            self.commands.setItemText(index, name)

    def move_command(self) -> None:
        index = self.commands.currentIndex()
        if index > 0:
            self.command_data[index - 1], self.command_data[index] = (
                self.command_data[index],
                self.command_data[index - 1],
            )
            self.commands.clear()
            self.commands.addItems([item["name"] for item in self.command_data])
            self.commands.setCurrentIndex(index - 1)

    def remove_command(self) -> None:
        index = self.commands.currentIndex()
        if index >= 0:
            self.command_data.pop(index)
            self.commands.removeItem(index)

    def save_state(self) -> dict:
        return {
            "port": self.port.currentText(),
            "baud": self.baud.currentText(),
            "bits": self.bits.currentText(),
            "parity": self.parity.currentText(),
            "stops": self.stops.currentText(),
            "encoding": self.encoding.text(),
            "rtscts": self.rtscts.isChecked(),
            "xonxoff": self.xonxoff.isChecked(),
            "dtr": self.dtr.isChecked(),
            "rts": self.rts.isChecked(),
            "reconnect": self.reconnect.isChecked(),
            "commands": self.command_data,
        }

    def load_state(self, state: dict) -> None:
        for key in ("port", "baud", "bits", "parity", "stops"):
            if key in state:
                getattr(self, key).setCurrentText(str(state[key]))
        self.encoding.setText(str(state.get("encoding", "utf-8")))
        for key in ("rtscts", "xonxoff", "dtr", "rts", "reconnect"):
            if key in state:
                getattr(self, key).setChecked(bool(state[key]))
        self.command_data = [
            item
            for item in state.get("commands", [])
            if isinstance(item, dict)
            and all(key in item for key in ("name", "text", "mode", "ending"))
        ]
        self.commands.clear()
        self.commands.addItems([item["name"] for item in self.command_data])
        self.reset_decoder()

    def shutdown(self) -> None:
        self.cyclic.setChecked(False)
        if self.service:
            self.service.stop()
        self.recording = False
        self.record.setText(tr("记录原始 RX", "Record raw RX"))
        self.connect_button.setText(tr("连接", "Connect"))


class ProtocolPage(QWidget):
    def __init__(self):
        super().__init__()
        self.parser = StreamParser(ProtocolConfig())
        self.live_frames = 0
        layout = page_layout(
            self,
            tr("通信协议分析", "Protocol analyzer"),
            tr(
                "长度字段 total = value + length_adjustment；所有偏移以字节计。",
                "Length rule: total = value + length_adjustment; all offsets use bytes.",
            ),
        )
        buttons = QHBoxLayout()
        self.example = combo([tr("自定义示例", "Custom example"), "Modbus RTU 01/03 response"])
        self.example.currentIndexChanged.connect(self.load_example)
        for text, handler in [
            (tr("应用配置 / 重置流", "Apply / reset stream"), self.apply_config),
            (tr("导入 JSON", "Import JSON"), self.import_config),
            (tr("导出 JSON", "Export JSON"), self.export_config),
        ]:
            button = QPushButton(text)
            button.clicked.connect(handler)
            buttons.addWidget(button)
        buttons.insertWidget(0, self.example)
        self.live = QCheckBox(tr("接收串口数据", "Receive serial data"))
        buttons.addWidget(self.live)
        layout.addLayout(buttons)
        split = QSplitter()
        self.config_text = editor(ProtocolConfig().to_json())
        self.result = editor(readonly=True)
        self.result.document().setMaximumBlockCount(10000)
        split.addWidget(self.config_text)
        split.addWidget(self.result)
        layout.addWidget(split, 1)
        input_row = QHBoxLayout()
        self.hex_input = QLineEdit("AA 55 02 10 20 31")
        parse = QPushButton(tr("解析 HEX", "Parse HEX"))
        parse.clicked.connect(self.parse_manual)
        file = QPushButton(tr("解析文件", "Parse file"))
        file.clicked.connect(self.parse_file)
        input_row.addWidget(self.hex_input, 1)
        input_row.addWidget(parse)
        input_row.addWidget(file)
        layout.addLayout(input_row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.task = TaskPanel()
        layout.addWidget(self.task)

    def load_example(self) -> None:
        config = (
            ProtocolConfig.modbus_example() if self.example.currentIndex() else ProtocolConfig()
        )
        self.config_text.setPlainText(config.to_json())
        self.apply_config()

    def apply_config(self) -> None:
        try:
            self.parser = StreamParser(ProtocolConfig.from_json(self.config_text.toPlainText()))
            self.result.clear()
            self.live_frames = 0
            self.status.setText(tr("配置已应用", "Configuration applied"))
        except Exception as exc:
            self.status.setText(str(exc))

    def import_config(self) -> None:
        path = choose_input(self, "JSON (*.json)")
        if path:
            try:
                if Path(path).stat().st_size > 1024 * 1024:
                    raise ValueError("Protocol JSON configuration exceeds the 1 MiB limit")
                text = Path(path).read_text("utf-8")
                ProtocolConfig.from_json(text)
                self.config_text.setPlainText(text)
                self.apply_config()
            except Exception as exc:
                error(self, exc)

    def export_config(self) -> None:
        try:
            config = ProtocolConfig.from_json(self.config_text.toPlainText())
            path = choose_output(self, "JSON (*.json)")
            if path:
                safe_save_text(path, config.to_json())
        except Exception as exc:
            error(self, exc)

    def show_frames(self, frames) -> None:
        lines = []
        for frame in frames:
            lines.append(
                f"@0x{frame.stream_offset:08X} [{len(frame.raw)} B] {frame.raw.hex(' ').upper()}"
            )
            for item in frame.fields:
                lines.append(
                    f"  {item.name}: offset={item.offset} length={item.length} "
                    f"raw={item.raw.hex(' ')} value={item.value}"
                )
        if lines:
            self.result.appendPlainText("\n".join(lines))
        self.live_frames += len(frames)
        self.status.setText(
            f"frames={self.live_frames}, discarded={self.parser.discarded}, "
            f"invalid={self.parser.invalid_frames}, buffered={len(self.parser.buffer)} · "
            f"{self.parser.last_error}"
        )

    def feed_data(self, data: bytes) -> None:
        if self.live.isChecked():
            try:
                self.show_frames(self.parser.feed(data))
            except (ValueError, TypeError) as exc:
                self.live.setChecked(False)
                self.status.setText(
                    tr(
                        "实时解析已停止；串口接收及已开启的原始记录独立运行。",
                        "Live parsing stopped; serial reception and raw recording continue.",
                    )
                    + f"\n{type(exc).__name__}: {exc}"
                )

    def parse_manual(self) -> None:
        try:
            self.show_frames(self.parser.feed(parse_hex(self.hex_input.text())))
        except Exception as exc:
            self.status.setText(str(exc))

    def parse_file(self) -> None:
        path = choose_input(self)
        if not path:
            return
        try:
            config = ProtocolConfig.from_json(self.config_text.toPlainText())
        except Exception as exc:
            error(self, exc)
            return

        def run(progress, cancel):
            parser = StreamParser(config)
            preview = []
            preview_bytes = 0
            count = 0
            size = Path(path).stat().st_size
            with Path(path).open("rb") as stream:
                while block := stream.read(65536):
                    if cancel.is_set():
                        raise CancelledError("Protocol file parsing cancelled")
                    for frame in parser.iter_feed(block, cancel=cancel):
                        count += 1
                        display_cost = len(frame.raw) * 3 + sum(
                            256 + len(field.name) * 4 + len(field.raw) * 7 for field in frame.fields
                        )
                        if len(preview) < 1000 and preview_bytes + display_cost <= 1024 * 1024:
                            preview.append(frame)
                            preview_bytes += display_cost
                    progress(int(stream.tell() * 100 / max(size, 1)))
            return parser, preview, count

        def show(value):
            self.parser, frames, count = value
            self.result.clear()
            self.live_frames = 0
            self.show_frames(frames)
            self.status.setText(
                f"Total frames={count}; preview={len(frames)} (≤1000 / 1 MiB text budget); "
                f"discarded={self.parser.discarded}; "
                f"invalid={self.parser.invalid_frames}; buffered={len(self.parser.buffer)}"
            )

        self.task.run(run, show)

    def save_state(self) -> dict:
        return {"config": self.config_text.toPlainText()}

    def load_state(self, state: dict) -> None:
        if "config" in state:
            self.config_text.setPlainText(str(state["config"]))
            self.apply_config()


class LogsPage(QWidget):
    def __init__(self):
        super().__init__()
        self.path = ""
        self.next_offset = 0
        self.page_history = [0]
        self.records = []
        self.follower: LogFollower | None = None
        self._follow_signature = None
        self._replace_partial_record = False
        self._partial_preview_offset: int | None = None
        self._highlight_error_shown = ""
        layout = page_layout(
            self,
            tr("日志分析", "Log analyzer"),
            tr(
                "分块扫描、分页预览；未识别的时间戳保留原始记录。",
                "Streaming scan and paged preview; unrecognized timestamps are retained.",
            ),
        )
        row = QHBoxLayout()
        open_button = QPushButton(tr("打开日志", "Open log"))
        open_button.clicked.connect(self.open_log)
        self.file_label = QLabel(tr("未打开文件", "No file"))
        self.file_label.setWordWrap(True)
        self.encoding = QLineEdit("auto")
        self.encoding.setMaximumWidth(100)
        row.addWidget(open_button)
        row.addWidget(self.file_label, 1)
        row.addWidget(QLabel(tr("编码", "Encoding")))
        row.addWidget(self.encoding)
        layout.addLayout(row)
        filters = QFormLayout()
        keywords_row = QHBoxLayout()
        self.keywords = QLineEdit()
        self.keywords.setPlaceholderText(tr("多个关键词用逗号分隔", "Comma-separated keywords"))
        self.operator = combo(["AND", "OR"])
        self.pattern = QLineEdit()
        self.pattern.setPlaceholderText(
            tr("正则表达式（每条记录 20ms 限时）", "Regex (20 ms timeout per record)")
        )
        self.level = combo(["ALL", "DEBUG", "INFO", "WARN", "ERROR", "FATAL", "TRACE"])
        for widget in [self.keywords, self.operator, self.pattern, self.level]:
            keywords_row.addWidget(widget)
        filters.addRow(tr("过滤", "Filter"), keywords_row)
        times = QHBoxLayout()
        self.start_time = QLineEdit()
        self.start_time.setPlaceholderText(
            tr("开始时间（ISO，可空）", "Start time (ISO, optional)")
        )
        self.end_time = QLineEdit()
        self.end_time.setPlaceholderText(tr("结束时间（ISO，可空）", "End time (ISO, optional)"))
        self.time_pattern = QLineEdit()
        self.time_pattern.setPlaceholderText(
            tr("自定义时间正则，捕获组1", "Custom timestamp regex, group 1")
        )
        self.time_format = QLineEdit("%Y-%m-%d %H:%M:%S")
        for widget in [self.start_time, self.end_time, self.time_pattern, self.time_format]:
            times.addWidget(widget)
        filters.addRow(tr("时间", "Time"), times)
        levels = QHBoxLayout()
        self.level_pattern = QLineEdit()
        self.level_pattern.setPlaceholderText(
            tr(
                "自定义等级正则，捕获组1；留空自动识别",
                "Custom level regex, group 1; empty = automatic",
            )
        )
        self.level_aliases = QLineEdit("{}")
        self.level_aliases.setPlaceholderText('{"E":"ERROR","W":"WARN"}')
        levels.addWidget(self.level_pattern, 1)
        levels.addWidget(self.level_aliases, 1)
        filters.addRow(tr("日志格式", "Log format"), levels)
        layout.addLayout(filters)
        buttons = QHBoxLayout()
        paging = QHBoxLayout()
        for text, handler in [
            (tr("扫描 / 统计", "Scan / statistics"), self.scan),
            (tr("导出全部匹配记录", "Export all matches"), self.export),
            (tr("上一页", "Previous page"), self.previous_page),
            (tr("下一页", "Next page"), self.next_page),
            (tr("计算所选两条时间差", "Selected pair time delta"), self.delta),
        ]:
            button = QPushButton(text)
            button.clicked.connect(handler)
            target = (
                paging if handler in (self.previous_page, self.next_page, self.delta) else buttons
            )
            target.addWidget(button)
        copy_button = QPushButton(tr("复制所选记录", "Copy selected records"))
        copy_button.clicked.connect(self.copy_records)
        paging.addWidget(copy_button)
        self.tail = QCheckBox(tr("实时追踪原始记录", "Follow raw"))
        self.tail.toggled.connect(self.start_following)
        buttons.addWidget(self.tail)
        layout.addLayout(buttons)
        layout.addLayout(paging)
        tabs = QTabWidget()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            [tr("偏移", "Offset"), tr("时间", "Timestamp"), tr("级别", "Level"), tr("日志", "Log")]
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.log_delegate = LogHighlightDelegate(self.table)
        self.table.setItemDelegateForColumn(3, self.log_delegate)
        copy_action = QAction(tr("复制所选记录", "Copy selected records"), self.table)
        copy_action.setShortcut(QKeySequence.StandardKey.Copy)
        copy_action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        copy_action.triggered.connect(self.copy_records)
        self.table.addAction(copy_action)
        self.statistics = editor(readonly=True)
        tabs.addTab(self.table, tr("记录", "Records"))
        tabs.addTab(self.statistics, tr("统计", "Statistics"))
        layout.addWidget(tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.task = TaskPanel()
        layout.addWidget(self.task)
        self.tail_timer = QTimer(self)
        self.tail_timer.setInterval(1000)
        self.tail_timer.timeout.connect(self.follow)
        self.tail_timer.start()

    def effective_encoding(self) -> str:
        return (
            detect_encoding(self.path)
            if self.encoding.text().lower() == "auto"
            else self.encoding.text()
        )

    def open_log(self) -> None:
        if self.task.busy:
            self.status.setText(tr("请等待当前任务结束", "Wait for the active task"))
            return
        path = choose_input(self, "Logs (*.txt *.log);;All files (*)")
        if path:
            self._close_follower()
            self._partial_preview_offset = None
            self.records = []
            self.table.setRowCount(0)
            self.path = path
            self.file_label.setText(path)
            self.page_history = [0]
            self.load_page(0)

    def show_records(self, records) -> None:
        self.records = records
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            for col, text in enumerate(
                [
                    f"0x{record.offset:X}",
                    str(record.timestamp or "—"),
                    record.level,
                    record.text + (" [preview truncated]" if record.truncated else ""),
                ]
            ):
                item = QTableWidgetItem(text)
                self.table.setItem(row, col, item)
        self.status.setText(f"{len(records)} records · next offset 0x{self.next_offset:X}")

    def load_page(self, offset: int) -> None:
        if not self.path or self.task.busy:
            return
        path = self.path
        try:
            encoding = self.effective_encoding()
            query = self.query()
            self.log_delegate.set_query(query)
        except Exception as exc:
            self.status.setText(str(exc))
            return

        def show(value):
            records, self.next_offset = value
            self._partial_preview_offset = (
                records[-1].offset if records and not records[-1].complete else None
            )
            self.show_records(records)
            self._close_follower()

        complete_only = self.tail.isChecked()
        self.task.run(
            lambda progress, cancel: read_page(
                path, offset, encoding=encoding, cancel=cancel, complete_only=complete_only
            ),
            show,
        )

    def next_page(self) -> None:
        if self.path and not self.task.busy:
            self.page_history.append(self.next_offset)
            self.load_page(self.next_offset)

    def previous_page(self) -> None:
        if len(self.page_history) > 1 and not self.task.busy:
            self.page_history.pop()
            self.load_page(self.page_history[-1])

    def query(self) -> LogQuery:
        return LogQuery(
            keywords=tuple(
                word.strip() for word in self.keywords.text().split(",") if word.strip()
            ),
            operator=self.operator.currentText(),
            pattern=self.pattern.text(),
            levels=() if self.level.currentText() == "ALL" else (self.level.currentText(),),
            start=dt.datetime.fromisoformat(self.start_time.text())
            if self.start_time.text()
            else None,
            end=dt.datetime.fromisoformat(self.end_time.text()) if self.end_time.text() else None,
            timestamp_pattern=self.time_pattern.text(),
            timestamp_format=self.time_format.text(),
            level_pattern=self.level_pattern.text(),
            level_aliases=json.loads(self.level_aliases.text()),
        )

    def scan(self, output: str | None = None) -> None:
        if self.task.busy:
            self.status.setText(tr("请等待当前任务结束", "Wait for the active task"))
            return
        if not self.path:
            self.status.setText(tr("请先打开日志", "Open a log first"))
            return
        # Freeze raw follow while showing a filtered result, so subsequent timer
        # polls cannot append unfiltered records to a search preview.
        self.tail.setChecked(False)
        try:
            query = self.query()
            query.validate()
            encoding = self.effective_encoding()
            path = self.path
            self.log_delegate.set_query(query)

            def show(summary):
                self._partial_preview_offset = None
                self.show_records(summary.preview)
                values = asdict(summary)
                values.pop("preview")
                self.statistics.setPlainText(json.dumps(values, indent=2, ensure_ascii=False))
                self.status.setText(
                    f"matched={summary.matched}/{summary.total}, preview≤1000, "
                    f"unparsed timestamps={summary.unparsed_timestamps}, "
                    f"long lines={summary.truncated_lines}"
                )
                if summary.truncated_lines:
                    self.status.setText(
                        self.status.text()
                        + " · "
                        + tr(
                            "超长记录关键词搜索完整内容；时间/等级仅识别前256KiB，预览已截断。",
                            "Long records: full keyword search; timestamp/level use first "
                            "256 KiB; preview is truncated.",
                        )
                    )

            self.task.run(
                lambda progress, cancel: scan_logs(
                    path,
                    query,
                    encoding=encoding,
                    output=output,
                    overwrite=True,
                    progress=progress,
                    cancel=cancel,
                ),
                show,
            )
        except Exception as exc:
            self.status.setText(str(exc))

    def export(self) -> None:
        if self.path:
            path = choose_output(self)
            if path:
                self.scan(path)

    def delta(self) -> None:
        rows = sorted({item.row() for item in self.table.selectedItems()})
        try:
            if len(rows) != 2:
                raise ValueError(
                    tr("请选择两条记录（Ctrl + 点击）", "Select two records (Ctrl + click)")
                )
            seconds = timestamp_delta(self.records[rows[0]], self.records[rows[1]])
            self.status.setText(f"Δt = {seconds:.6f} s")
        except Exception as exc:
            self.status.setText(str(exc))

    def copy_records(self) -> None:
        rows = sorted({item.row() for item in self.table.selectedItems()})
        if not rows:
            self.status.setText(tr("请先选择日志记录", "Select log records first"))
            return
        records = [self.records[row] for row in rows]
        if sum(len(record.text) for record in records) > 16 * 1024 * 1024:
            self.status.setText(
                tr(
                    "复制内容超过16MiB，请减少选择或导出文件。",
                    "Copy exceeds 16 MiB; select fewer records or export a file.",
                )
            )
            return
        QApplication.clipboard().setText("\n".join(record.text for record in records))
        self.status.setText(
            tr("已复制所选记录", "Selected records copied")
            + (
                tr(
                    "；超长记录仅复制256KiB预览，请导出原始数据。",
                    "; long records copy their 256 KiB preview; export for full data.",
                )
                if any(record.truncated for record in records)
                else ""
            )
        )

    def follow(self) -> None:
        if (
            self.log_delegate.last_error
            and self._highlight_error_shown != self.log_delegate.last_error
        ):
            self._highlight_error_shown = self.log_delegate.last_error
            self.status.setText(self.log_delegate.last_error)
        if self.task.busy:
            return
        if not self.tail.isChecked() or not self.path:
            self._close_follower()
            return
        try:
            query = self.query()
            query.validate()
            signature = (self.path, self.encoding.text(), query)
            if self.follower is None or signature != self._follow_signature:
                offset = self.follower.offset if self.follower else self.next_offset
                self._close_follower()
                if self._partial_preview_offset is not None:
                    offset = self._partial_preview_offset
                    self._replace_partial_record = True
                preference = self.encoding.text().strip()
                encoding = "auto" if preference.lower() == "auto" else preference
                self.follower = LogFollower(
                    self.path, encoding=encoding, query=query, offset=offset
                )
                self._follow_signature = signature
                self.log_delegate.set_query(query)
            follower = self.follower

            def show(batch):
                self.next_offset = batch.offset
                if batch.records:
                    # Keep a bounded display of recent records across polls. Full
                    # contents stay in the source file and can be scanned/exported.
                    previous = self.records[:-1] if self._replace_partial_record else self.records
                    self._replace_partial_record = False
                    self._partial_preview_offset = None
                    self.show_records((previous + batch.records)[-1000:])
                    self.table.scrollToBottom()
                text = f"Follow raw · next=0x{batch.offset:X}, pending={batch.pending_bytes} B" + (
                    " · " + "; ".join(batch.events) if batch.events else ""
                )
                self.status.setText(text)

            self.task.run(lambda progress, cancel: follower.poll(limit=500, cancel=cancel), show)
        except Exception as exc:
            self.tail.setChecked(False)
            self._close_follower()
            self.status.setText(str(exc))

    def start_following(self, enabled: bool) -> None:
        if enabled:
            if self._partial_preview_offset is not None:
                self.next_offset = self._partial_preview_offset
            self.status.setText(
                tr(
                    "从当前偏移追踪原始记录；使用扫描执行过滤。",
                    "Following raw records from the current offset; use Scan to filter.",
                )
            )
        elif not self.task.busy:
            self._close_follower()

    def _close_follower(self) -> None:
        if self.follower is not None:
            self.follower.close()
            self.follower = None
        self._follow_signature = None
        self._replace_partial_record = False

    def shutdown(self) -> None:
        self.tail_timer.stop()
        self.tail.setChecked(False)
        if self.task.busy:
            self.task.cancel_event.set()
        else:
            self._close_follower()

    def save_state(self) -> dict:
        return {
            "encoding": self.encoding.text(),
            "timestamp_pattern": self.time_pattern.text(),
            "timestamp_format": self.time_format.text(),
            "level_pattern": self.level_pattern.text(),
            "level_aliases": self.level_aliases.text(),
        }

    def load_state(self, state: dict) -> None:
        self.encoding.setText(str(state.get("encoding", "auto")))
        self.time_pattern.setText(str(state.get("timestamp_pattern", "")))
        self.time_format.setText(str(state.get("timestamp_format", "%Y-%m-%d %H:%M:%S")))
        self.level_pattern.setText(str(state.get("level_pattern", "")))
        self.level_aliases.setText(str(state.get("level_aliases", "{}")))
