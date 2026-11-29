import threading

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from embedded_toolkit.app import MainWindow
from embedded_toolkit.services.settings import SettingsStore
from embedded_toolkit.ui.common import TaskPanel, Worker
from embedded_toolkit.ui.theme import apply_theme


def test_shell_navigation_settings_and_geometry(qtbot, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    window = MainWindow(store, [("test", "01   Test", QWidget)])
    qtbot.addWidget(window)
    window.show()
    assert window.minimumWidth() == 1000
    assert window.stack.count() == 2
    window.navigation.setCurrentRow(1)
    assert window.stack.currentWidget() is window.settings_page
    window._toggle_sidebar()
    assert window.sidebar.maximumWidth() == 76
    window._toggle_sidebar()
    assert window.navigation.item(0).text() == "01   Test"
    window.settings_page.theme.setCurrentIndex(window.settings_page.theme.findData("dark"))
    window._apply_settings()
    assert store.data["theme"] == "dark"
    window.close()
    assert SettingsStore(store.path).load()["geometry"]


@pytest.mark.parametrize("theme", ["system", "light", "dark"])
def test_theme(qapp, theme):
    apply_theme(qapp, theme)


def test_invalid_theme(qapp):
    with pytest.raises(ValueError):
        apply_theme(qapp, "invalid")


def test_background_result_is_delivered_on_gui_thread(qtbot):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    label = QLabel()
    qtbot.addWidget(label)
    main_thread = threading.get_ident()

    def calculate(progress, cancel):
        assert threading.get_ident() != main_thread
        progress(50)
        return "done"

    def receive(result):
        assert QThread.currentThread() == QApplication.instance().thread()
        label.setText(result)

    panel.run(calculate, receive)
    qtbot.waitUntil(lambda: not panel.busy)
    assert label.text() == "done"
    assert panel.progress.value() == 100


def test_worker_errors_and_cooperative_cancel(qtbot):
    panel = TaskPanel()
    qtbot.addWidget(panel)

    def calculate(progress, cancel):
        if not cancel.wait(2):
            raise RuntimeError("did not cancel")
        raise ValueError("cancelled at offset 128")

    panel.run(calculate, lambda result: None)
    assert not panel.run(calculate, lambda result: None)
    panel.cancel_button.click()
    qtbot.waitUntil(lambda: not panel.busy)
    assert "offset 128" in panel.message.text()


def test_finished_signal_retains_worker_until_pool_has_returned(qtbot, monkeypatch):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    emitted = threading.Event()
    release = threading.Event()
    original = Worker.run
    received = []

    def hold_after_finished(worker):
        original(worker)
        emitted.set()
        release.wait(5)

    with monkeypatch.context() as patch:
        patch.setattr(Worker, "run", hold_after_finished)
        panel.run(lambda progress, cancel: "first", received.append)
        try:
            qtbot.waitUntil(emitted.is_set)
            qtbot.waitUntil(lambda: received == ["first"])
            qtbot.wait(20)
            assert panel.busy
            assert panel.worker is not None
            assert not panel.run(lambda progress, cancel: "wrong", received.append)
        finally:
            release.set()
        qtbot.waitUntil(lambda: not panel.busy)
    assert panel.worker is None
    assert panel.result_callback is None
    panel.run(lambda progress, cancel: "second", received.append)
    qtbot.waitUntil(lambda: not panel.busy)
    assert received == ["first", "second"]
