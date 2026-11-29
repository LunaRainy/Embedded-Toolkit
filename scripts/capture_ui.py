"""Render only the application's own widgets with isolated default settings."""

import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication

from embedded_toolkit.app import MainWindow
from embedded_toolkit.services.settings import SettingsStore
from embedded_toolkit.ui.theme import apply_theme

app = QApplication(sys.argv)
app.setStyle("Fusion")
# Windows' offscreen plugin does not expose the native font database. Register
# installed fonts for screenshots only; no proprietary fonts enter the package.
if sys.platform == "win32" and app.platformName() == "offscreen":
    font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in ("segoeui.ttf", "msyh.ttc", "consola.ttf", "seguisym.ttf"):
        if (font_dir / name).exists():
            QFontDatabase.addApplicationFont(str(font_dir / name))
    app.setFont(QFont("Microsoft YaHei"))
    QFont.insertSubstitution("monospace", "Consolas")
    QFont.insertSubstitution("Courier", "Consolas")
output = Path("docs/screenshots")
output.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory() as directory:
    for language, theme, width, height, row, suffix in (
        ("zh_CN", "light", 1366, 768, 1, ""),
        ("en", "dark", 1920, 1080, 0, ""),
        ("zh_CN", "light", 1366, 768, 6, "-flash"),
        ("en", "dark", 1000, 650, 6, "-flash"),
    ):
        store = SettingsStore(Path(directory) / f"{language}.json")
        store.data.update({"language": language, "theme": theme})
        apply_theme(app, theme)
        window = MainWindow(store)
        window.resize(width, height)
        window.show()
        window.navigation.setCurrentRow(row)
        app.processEvents()
        window.grab().save(str(output / f"{language}-{theme}-{width}x{height}{suffix}.png"))
        window.close()
        app.processEvents()
