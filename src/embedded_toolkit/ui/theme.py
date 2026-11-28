"""Low-decoration accessible palettes, including operating-system theme changes."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


def apply_theme(app: QApplication, theme: str) -> None:
    if theme not in ("system", "light", "dark"):
        raise ValueError(f"Unknown theme: {theme}")
    dark = theme == "dark" or (
        theme == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    )
    bg, panel, text, muted, border = (
        ("#171b22", "#202630", "#e7edf4", "#a5b0c0", "#384354")
        if dark
        else ("#f3f5f8", "#ffffff", "#202a38", "#536174", "#ccd3dd")
    )
    palette = QPalette()
    for role, color in (
        (QPalette.ColorRole.Window, bg),
        (QPalette.ColorRole.WindowText, text),
        (QPalette.ColorRole.Base, panel),
        (QPalette.ColorRole.AlternateBase, bg),
        (QPalette.ColorRole.Text, text),
        (QPalette.ColorRole.Button, panel),
        (QPalette.ColorRole.ButtonText, text),
        (QPalette.ColorRole.ToolTipBase, panel),
        (QPalette.ColorRole.ToolTipText, text),
        (QPalette.ColorRole.Highlight, "#2878d0"),
        (QPalette.ColorRole.HighlightedText, "#ffffff"),
        (QPalette.ColorRole.PlaceholderText, muted),
    ):
        palette.setColor(role, QColor(color))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor(muted))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor(muted))
    app.setPalette(palette)
    app.setStyleSheet(f"""
        QWidget {{ font-size: 13px; }}
        QMainWindow, QStackedWidget {{ background: {bg}; }}
        QLabel#pageTitle {{ font-size: 22px; font-weight: 600; padding-bottom: 4px; }}
        QLabel#subtitle {{ color: {muted}; padding-bottom: 10px; }}
        QLabel#brand {{ font-size: 16px; font-weight: 600; padding: 14px 8px; }}
        QListWidget#navigation {{ border: none; background: {panel}; outline: none; }}
        QListWidget#navigation::item {{ padding: 13px 10px; border-left: 3px solid transparent; }}
        QListWidget#navigation::item:selected {{ background: {bg}; color: #3d91ed;
            border-left: 3px solid #2878d0; }}
        QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox,
        QTableWidget, QTableView {{ background: {panel}; border: 1px solid {border};
            border-radius: 3px; padding: 5px; selection-background-color: #2878d0; }}
        QPushButton {{ background: {panel}; border: 1px solid {border}; border-radius: 3px;
            padding: 6px 12px; min-height: 20px; }}
        QPushButton:hover {{ border-color: #2878d0; }}
        QPushButton:pressed {{ background: {bg}; }}
        QPushButton:disabled {{ color: {muted}; }}
        QGroupBox {{ border: 1px solid {border}; border-radius: 3px;
            margin-top: 15px; padding-top: 14px; font-weight: 600; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
        QHeaderView::section {{ background: {bg}; color: {text}; padding: 7px;
            border: 1px solid {border}; }}
        QTabBar::tab {{ padding: 9px 16px; }}
        QStatusBar {{ border-top: 1px solid {border}; color: {muted}; }}
        QProgressBar {{ border: 1px solid {border}; text-align: center; }}
        QProgressBar::chunk {{ background: #2878d0; }}
    """)
