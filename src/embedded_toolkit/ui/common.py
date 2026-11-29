"""Shared widgets. Worker callbacks never touch GUI objects."""

import gc
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

LANGUAGE = "zh_CN"
FILE_OPENED: Callable[[str], None] | None = None
_active_tasks = 0
_restore_gc = False


def _begin_task_collection() -> None:
    """Collect QObject cycles on the GUI thread, never during worker allocation."""
    global _active_tasks, _restore_gc
    if not _active_tasks:
        _restore_gc = gc.isenabled()
        gc.collect()
        gc.disable()
    _active_tasks += 1


def _end_task_collection() -> None:
    global _active_tasks
    _active_tasks -= 1
    if not _active_tasks:
        gc.collect()
        if _restore_gc:
            gc.enable()


def tr(zh: str, en: str | None = None) -> str:
    return en if LANGUAGE == "en" and en is not None else zh


def mono(widget: QWidget) -> QWidget:
    widget.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    return widget


def editor(text: str = "", readonly: bool = False) -> QPlainTextEdit:
    result = QPlainTextEdit(text)
    result.setReadOnly(readonly)
    result.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    mono(result)
    return result


def error(parent: QWidget, exc: Exception | str) -> None:
    QMessageBox.warning(parent, tr("操作失败", "Operation failed"), str(exc))


def choose_input(parent: QWidget, file_filter: str = "All files (*)") -> str:
    path, _ = QFileDialog.getOpenFileName(parent, tr("打开文件", "Open file"), "", file_filter)
    if path and FILE_OPENED is not None:
        FILE_OPENED(path)
    return path


def choose_output(parent: QWidget, file_filter: str = "All files (*)") -> str:
    # QFileDialog performs explicit overwrite confirmation on every existing destination.
    path, _ = QFileDialog.getSaveFileName(parent, tr("保存文件", "Save file"), "", file_filter)
    return path


class WorkerSignals(QObject):
    progress = Signal(int)
    succeeded = Signal(object)
    failed = Signal(str)
    finished = Signal()


class Worker(QRunnable):
    def __init__(self, function: Callable, cancel: threading.Event):
        super().__init__()
        # Keep destruction in the GUI thread after the pool has returned from
        # run(). Qt auto-deletion can race Shiboken's deferred wrapper deletion.
        self.setAutoDelete(False)
        self.function = function
        self.cancel = cancel
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.function(self.signals.progress.emit, self.cancel)
            self.signals.succeeded.emit(result)
        except Exception as exc:  # UI boundary: errors are always surfaced.
            self.signals.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            self.signals.finished.emit()


class TaskPanel(QWidget):
    """One cancellable task per panel, delivered through queued Qt signals.

    run(function, on_result): function(progress_callable, cancel_event) -> object.
    on_result runs in the GUI thread. Raise an exception for a failed/cancelled task.
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.cancel_event = threading.Event()
        self.worker: Worker | None = None
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self._finish_timer = QTimer(self)
        self._finish_timer.setSingleShot(True)
        self._finish_timer.timeout.connect(self._finished)
        self.busy = False
        self.result_callback: Callable | None = None
        self._disabled: list[QWidget] = []
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.message = QLabel(tr("就绪", "Ready"))
        self.message.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setMaximumWidth(240)
        self.cancel_button = QPushButton(tr("取消任务", "Cancel task"))
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_event.set)
        layout.addWidget(self.message, 1)
        layout.addWidget(self.progress)
        layout.addWidget(self.cancel_button)

    def run(self, function: Callable, on_result: Callable[[Any], None]) -> bool:
        if self.busy:
            self.message.setText(tr("请等待当前任务结束", "Wait for the active task"))
            return False
        self.busy = True
        self.cancel_event.clear()
        self.result_callback = on_result
        self.progress.setValue(0)
        self.message.setText(tr("正在处理…", "Working…"))
        self.cancel_button.setEnabled(True)
        self.worker = Worker(function, self.cancel_event)
        self.worker.signals.progress.connect(self.progress.setValue)
        self.worker.signals.succeeded.connect(self._succeeded)
        self.worker.signals.failed.connect(self.message.setText)
        self.worker.signals.finished.connect(self._finished)
        # Prevent editing mutable document/config state while its worker reads it.
        # Keep this panel enabled so cancellation remains available.
        parent = self.parentWidget()
        if parent is not None:
            self._disabled = [
                widget
                for widget in parent.findChildren(
                    QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly
                )
                if widget is not self and widget.isEnabled()
            ]
            for widget in self._disabled:
                widget.setEnabled(False)
        _begin_task_collection()
        try:
            self.pool.start(self.worker)
        except Exception as exc:
            self._finished()
            self.message.setText(f"{type(exc).__name__}: {exc}")
            return False
        return True

    @Slot(object)
    def _succeeded(self, result: Any) -> None:
        try:
            if self.result_callback is not None:
                self.result_callback(result)
            self.progress.setValue(100)
            self.message.setText(tr("操作完成", "Complete"))
        except Exception as exc:
            self.message.setText(f"{type(exc).__name__}: {exc}")

    @Slot()
    def _finished(self) -> None:
        if not self.busy:
            return
        # finished is emitted inside run(), before QThreadPool has unwound its
        # virtual call. Retain the runnable and busy state until that is done.
        if not self.pool.waitForDone(0):
            self._finish_timer.start(1)
            return
        self.busy = False
        self.cancel_button.setEnabled(False)
        for widget in self._disabled:
            widget.setEnabled(True)
        self._disabled = []
        self.result_callback = None
        self.worker = None
        _end_task_collection()


def page_layout(parent: QWidget, title: str, description: str = "") -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(24, 20, 24, 20)
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    layout.addWidget(heading)
    if description:
        subtitle = QLabel(description)
        subtitle.setWordWrap(True)
        subtitle.setObjectName("subtitle")
        layout.addWidget(subtitle)
    return layout


def safe_save_text(path: str | Path, text: str) -> None:
    from embedded_toolkit.core.files import atomic_output

    with atomic_output(path, overwrite=True) as stream:
        stream.write(text.encode("utf-8"))
