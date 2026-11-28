"""Render only the application's own widgets with isolated default settings."""

import sys
import tempfile
from pathlib import Path

from PySide6.QtWidgets import QApplication

from embedded_toolkit.app import MainWindow
from embedded_toolkit.services.settings import SettingsStore
from embedded_toolkit.ui.theme import apply_theme

app = QApplication(sys.argv)
app.setStyle("Fusion")
output = Path("docs/screenshots")
output.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory() as directory:
    for language, theme, width, height, row in (
        ("zh_CN", "light", 1366, 768, 1),
        ("en", "dark", 1920, 1080, 0),
    ):
        store = SettingsStore(Path(directory) / f"{language}.json")
        store.data.update({"language": language, "theme": theme})
        apply_theme(app, theme)
        window = MainWindow(store)
        window.resize(width, height)
        window.show()
        window.navigation.setCurrentRow(row)
        app.processEvents()
        window.grab().save(str(output / f"{language}-{theme}-{width}x{height}.png"))
        window.close()
        app.processEvents()
