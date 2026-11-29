"""Desktop application entry point and module navigation."""

import copy
import importlib
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QByteArray, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFormLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from embedded_toolkit import __version__
from embedded_toolkit.services.settings import SettingsError, SettingsStore
from embedded_toolkit.ui import common
from embedded_toolkit.ui.common import TaskPanel, error, page_layout, tr
from embedded_toolkit.ui.theme import apply_theme

# Symbol, Chinese label, English label, module, class. Missing modules are not advertised.
MODULES = [
    ("01", "串口调试", "Serial terminal", "communication_pages", "SerialPage"),
    ("02", "寄存器编辑", "Register editor", "calculation_pages", "RegisterPage"),
    ("03", "固件分析", "Firmware analysis", "firmware_pages", "FirmwarePage"),
    ("04", "二进制编辑与比较", "Binary editor & diff", "firmware_pages", "BinaryPage"),
    ("05", "CRC 与校验", "CRC & checksums", "calculation_pages", "ChecksumPage"),
    ("06", "数据与进制转换", "Data conversion", "calculation_pages", "ConverterPage"),
    ("07", "Flash 分区", "Flash layout", "firmware_pages", "FlashPage"),
    ("08", "通信协议分析", "Protocol analysis", "communication_pages", "ProtocolPage"),
    ("09", "日志分析", "Log analysis", "communication_pages", "LogsPage"),
]


class SettingsPage(QWidget):
    applied = Signal()

    def __init__(self, store: SettingsStore):
        super().__init__()
        self.store = store
        layout = page_layout(
            self,
            tr("应用设置", "Settings"),
            tr(
                "所有配置保存在本机应用数据目录。",
                "Settings are stored in the local app data directory.",
            ),
        )
        form = QFormLayout()
        self.theme = QComboBox()
        for zh, en, value in (
            ("跟随系统", "System", "system"),
            ("浅色", "Light", "light"),
            ("深色", "Dark", "dark"),
        ):
            self.theme.addItem(tr(zh, en), value)
        self.theme.setCurrentIndex(self.theme.findData(store.data["theme"]))
        self.language = QComboBox()
        self.language.addItem("简体中文", "zh_CN")
        self.language.addItem("English", "en")
        self.language.setCurrentIndex(self.language.findData(store.data["language"]))
        self.max_lines = QSpinBox()
        self.max_lines.setRange(100, 1000000)
        self.max_lines.setValue(store.data["serial"].get("max_lines", 100000))
        form.addRow(tr("主题", "Theme"), self.theme)
        form.addRow(tr("语言", "Language"), self.language)
        form.addRow(tr("串口显示行数上限", "Serial display line limit"), self.max_lines)
        path = QLabel(str(store.path))
        path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        path.setWordWrap(True)
        form.addRow(tr("配置文件", "Configuration file"), path)
        layout.addLayout(form)
        apply_button = QPushButton(tr("应用设置", "Apply settings"))
        apply_button.clicked.connect(self.apply)
        layout.addWidget(apply_button)
        notice = QLabel(
            tr(
                "语言切换会重建工作区；请先保存编辑内容。活动任务或串口连接期间禁止切换。\n"
                "默认不记录固件内容或串口数据。应用不访问网络，不包含烧录操作。",
                "Changing language rebuilds workspaces; save edits first. Active tasks or serial "
                "connections prevent switching.\nFirmware and serial contents are not saved by "
                "default. The app is offline and contains no flashing operations.",
            )
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)
        layout.addStretch()

    def apply(self) -> None:
        self.applied.emit()


class MainWindow(QMainWindow):
    def __init__(
        self,
        store: SettingsStore,
        page_factories: list[tuple[str, str, Callable[[], QWidget]]] | None = None,
    ):
        super().__init__()
        self.store = store
        self.factories = page_factories
        self.pages: dict[str, QWidget] = {}
        self.setWindowTitle(f"Embedded Toolkit {__version__}")
        self.setMinimumSize(1000, 650)
        self.resize(1366, 850)
        common.LANGUAGE = store.data["language"]
        common.FILE_OPENED = store.add_recent
        try:
            self._build()
        except SettingsError:
            self._shutdown_pages()
            self.deleteLater()
            raise
        geometry = store.data.get("geometry")
        if geometry:
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
        QApplication.instance().styleHints().colorSchemeChanged.connect(self._system_theme)

    def _build(self) -> None:
        if self.centralWidget() is not None:
            old = self.takeCentralWidget()
            old.deleteLater()
        splitter = QSplitter()
        self.sidebar = QWidget()
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(10, 10, 10, 10)
        self.brand = QLabel("EMBEDDED\nTOOLKIT")
        self.brand.setObjectName("brand")
        side.addWidget(self.brand)
        self.navigation = QListWidget()
        self.navigation.setObjectName("navigation")
        side.addWidget(self.navigation, 1)
        side.addWidget(QLabel(f"v{__version__}  ·  OFFLINE"))
        self.stack = QStackedWidget()
        self.pages = {}
        factories = self.factories
        if factories is None:
            factories = []
            for number, zh, en, module_name, class_name in MODULES:
                qualified = f"embedded_toolkit.ui.{module_name}"
                try:
                    module = importlib.import_module(qualified)
                except ModuleNotFoundError as exc:
                    if exc.name == qualified:
                        continue
                    raise
                factories.append(
                    (class_name, f"{number}   {tr(zh, en)}", getattr(module, class_name))
                )
        for key, label, constructor in factories:
            page = constructor()
            self.pages[key] = page
            area = QScrollArea()
            area.setFrameShape(QScrollArea.Shape.NoFrame)
            area.setWidgetResizable(True)
            area.setWidget(page)
            self.stack.addWidget(area)
            item = QListWidgetItem(label)
            item.setToolTip(label)
            self.navigation.addItem(item)
        self.settings_page = SettingsPage(self.store)
        self.settings_page.applied.connect(self._apply_settings)
        self.stack.addWidget(self.settings_page)
        settings_label = "10   " + tr("应用设置", "Settings")
        settings_item = QListWidgetItem(settings_label)
        settings_item.setToolTip(settings_label)
        self.navigation.addItem(settings_item)
        self.navigation.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.navigation.setCurrentRow(0)
        splitter.addWidget(self.sidebar)
        splitter.addWidget(self.stack)
        splitter.setSizes([230, 1100])
        splitter.setCollapsible(0, False)
        self.setCentralWidget(splitter)
        self.sidebar.setMinimumWidth(68)
        self.sidebar.setMaximumWidth(260)
        self.menuBar().clear()
        view = self.menuBar().addMenu(tr("视图", "View"))
        collapse = QAction(tr("折叠/展开导航", "Collapse/expand navigation"), self)
        collapse.setShortcut("Ctrl+B")
        collapse.triggered.connect(self._toggle_sidebar)
        view.addAction(collapse)
        settings_action = QAction(tr("设置", "Settings"), self)
        settings_action.triggered.connect(
            lambda: self.navigation.setCurrentRow(self.stack.count() - 1)
        )
        view.addAction(settings_action)
        help_menu = self.menuBar().addMenu(tr("帮助", "Help"))
        about = QAction(tr("关于 Embedded Toolkit", "About Embedded Toolkit"), self)
        about.triggered.connect(self._about)
        help_menu.addAction(about)
        self.statusBar().showMessage(tr("就绪 · 本地离线运行", "Ready · running offline"))
        serial = self.pages.get("SerialPage")
        protocol = self.pages.get("ProtocolPage")
        if serial is not None and protocol is not None:
            serial.received.connect(protocol.feed_data)
        self._restore_module_state()
        if serial is not None and hasattr(serial, "set_max_lines"):
            serial.set_max_lines(self.store.data["serial"].get("max_lines", 100000))

    def _restore_module_state(self) -> None:
        for key, page in self.pages.items():
            if hasattr(page, "load_state"):
                try:
                    page.load_state(self.store.data.get("modules", {}).get(key, {}))
                except (ValueError, TypeError, OverflowError) as exc:
                    self.store.error = f"{self.store.path}: {key}: {exc}"
                    raise SettingsError(self.store.error) from exc

    def _save_module_state(self) -> None:
        values = dict(self.store.data.get("modules", {}))
        for key, page in self.pages.items():
            if hasattr(page, "save_state"):
                values[key] = page.save_state()
        self.store.data["modules"] = values

    def _toggle_sidebar(self) -> None:
        collapsed = self.sidebar.maximumWidth() == 76
        self.sidebar.setMaximumWidth(260 if collapsed else 76)
        self.brand.setText("EMBEDDED\nTOOLKIT" if collapsed else "ET")
        for i in range(self.navigation.count()):
            item = self.navigation.item(i)
            item.setText(item.toolTip() if collapsed else item.text().split(" ")[0])

    def _system_theme(self) -> None:
        if self.store.data["theme"] == "system":
            apply_theme(QApplication.instance(), "system")

    def _active(self) -> bool:
        if any(panel.busy for panel in self.findChildren(TaskPanel)):
            return True
        serial = self.pages.get("SerialPage")
        return bool(serial is not None and getattr(serial, "is_connected", False))

    def _apply_settings(self) -> None:
        language = self.settings_page.language.currentData()
        changed = language != self.store.data["language"]
        if changed and self._active():
            error(
                self,
                tr("请先断开串口并结束任务。", "Disconnect serial and finish active tasks first."),
            )
            return
        if changed and self.pages:
            answer = QMessageBox.question(
                self,
                tr("切换语言", "Change language"),
                tr(
                    "重建工作区会清空未保存编辑，继续？",
                    "Rebuild workspaces and discard unsaved edits?",
                ),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        previous = copy.deepcopy(self.store.data)
        try:
            self._save_module_state()
            self.store.data["theme"] = self.settings_page.theme.currentData()
            self.store.data["language"] = language
            self.store.data["serial"]["max_lines"] = self.settings_page.max_lines.value()
            self.store.save()
        except (OSError, ValueError, RuntimeError) as exc:
            self.store.data = previous
            error(self, exc)
            return
        apply_theme(QApplication.instance(), self.store.data["theme"])
        serial_page = self.pages.get("SerialPage")
        if serial_page is not None and hasattr(serial_page, "set_max_lines"):
            serial_page.set_max_lines(self.store.data["serial"]["max_lines"])
        if changed:
            self._shutdown_pages()
            common.LANGUAGE = language
            self._build()
            self.navigation.setCurrentRow(self.stack.count() - 1)
        self.statusBar().showMessage(tr("设置已保存", "Settings saved"), 4000)

    def _about(self) -> None:
        QMessageBox.about(
            self,
            "Embedded Toolkit",
            f"Embedded Toolkit {__version__}\nMIT License\nPython 3.12 · PySide6\n"
            + tr("离线嵌入式工程工具箱。", "Offline embedded engineering tools."),
        )

    def _shutdown_pages(self) -> None:
        for page in self.pages.values():
            if hasattr(page, "shutdown"):
                page.shutdown()

    def closeEvent(self, event: QCloseEvent) -> None:
        panels = [p for p in self.findChildren(TaskPanel) if p.busy]
        if panels:
            for panel in panels:
                panel.cancel_event.set()
            self.statusBar().showMessage(
                tr(
                    "正在取消任务；任务结束后再次关闭。",
                    "Cancelling tasks; close again when finished.",
                )
            )
            event.ignore()
            return
        try:
            self._save_module_state()
            self.store.data["geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
            self.store.save()
            self._shutdown_pages()
        except (OSError, ValueError, RuntimeError) as exc:
            error(self, exc)
            event.ignore()
            return
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Embedded Toolkit")
    app.setOrganizationName("EmbeddedToolkit")
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    path = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation))
    store = SettingsStore(path / "settings.json")
    while True:
        try:
            store.load()
            apply_theme(app, store.data["theme"])
            window = MainWindow(store)
            break
        except SettingsError as exc:
            answer = QMessageBox.question(
                None,
                "配置文件损坏 / Damaged configuration",
                f"{exc}\n保留损坏文件并恢复默认设置？\nKeep damaged file and restore defaults?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return 1
            try:
                store.recover()
            except OSError as recovery_error:
                QMessageBox.critical(None, "Configuration error", str(recovery_error))
                return 1
    window.show()
    if "--smoke-test" in sys.argv:
        QTimer.singleShot(800, window.close)
    return app.exec()
