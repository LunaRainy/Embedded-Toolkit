import pytest

from embedded_toolkit import app as application
from embedded_toolkit.app import MainWindow
from embedded_toolkit.services.settings import SettingsError, SettingsStore


@pytest.mark.parametrize("language", ["zh_CN", "en"])
def test_all_ten_pages_navigation_and_preferences(qtbot, tmp_path, language):
    store = SettingsStore(tmp_path / "settings.json")
    store.data["language"] = language
    window = MainWindow(store)
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    assert window.navigation.count() == 10
    for index in range(10):
        window.navigation.setCurrentRow(index)
        assert window.stack.currentIndex() == index
    assert set(window.pages) == {
        "SerialPage",
        "RegisterPage",
        "FirmwarePage",
        "BinaryPage",
        "ChecksumPage",
        "ConverterPage",
        "FlashPage",
        "ProtocolPage",
        "LogsPage",
    }
    serial = window.pages["SerialPage"]
    serial.baud.setCurrentText("230400")
    window.close()
    loaded = SettingsStore(store.path)
    loaded.load()
    restored = MainWindow(loaded)
    qtbot.addWidget(restored)
    assert restored.pages["SerialPage"].baud.currentText() == "230400"
    restored.close()


def test_serial_protocol_signal_integration(qtbot, tmp_path):
    window = MainWindow(SettingsStore(tmp_path / "settings.json"))
    qtbot.addWidget(window)
    serial = window.pages["SerialPage"]
    protocol = window.pages["ProtocolPage"]
    protocol.live.setChecked(True)
    # Custom example total length = payload length + 4; checksum is sum8.
    frame = bytes.fromhex("AA 55 02 11 22 34")
    serial.received.emit(frame[:3])
    assert protocol.live_frames == 0
    serial.received.emit(frame[3:] + frame)
    assert protocol.live_frames == 2
    assert protocol.parser.discarded == 0
    window.close()


def test_settings_apply_reports_invalid_workspace_and_preserves_store(qtbot, tmp_path, monkeypatch):
    store = SettingsStore(tmp_path / "settings.json")
    window = MainWindow(store)
    qtbot.addWidget(window)
    window.show()
    store.save()
    original = store.path.read_bytes()
    messages = []
    with monkeypatch.context() as patch:
        patch.setattr(application, "error", lambda parent, exc: messages.append(str(exc)))
        patch.setattr(
            window.pages["FlashPage"],
            "save_state",
            lambda: (_ for _ in ()).throw(ValueError("Flash editor exceeds limit")),
        )
        window.settings_page.theme.setCurrentIndex(2)
        window._apply_settings()
        assert messages == ["Flash editor exceeds limit"]
        assert store.path.read_bytes() == original
        assert store.data["theme"] == "system"
        assert "modules" not in store.data
    window.close()


def test_invalid_saved_workspace_enters_recovery_without_losing_original(qtbot, tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    store.data["modules"] = {"FlashPage": {"editor": {"version": 999}}}
    store.save()
    original = store.path.read_bytes()
    store.load()
    with pytest.raises(SettingsError, match="FlashPage.*state version"):
        MainWindow(store)
    with pytest.raises(SettingsError, match="Recover"):
        store.save()
    assert store.path.read_bytes() == original
    backup = store.recover()
    assert backup.read_bytes() == original
    restored = MainWindow(store)
    qtbot.addWidget(restored)
    restored.close()
