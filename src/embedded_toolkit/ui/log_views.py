"""Bounded substring highlighting for log cells, using plain-text Qt layouts."""

import time

import regex
from PySide6.QtCore import QPointF, QSize
from PySide6.QtGui import QColor, QPalette, QTextCharFormat, QTextLayout, QTextOption
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from embedded_toolkit.core.logs import LogQuery


def highlight_spans(
    text: str,
    query: LogQuery,
    max_chars: int = 262144,
    max_spans: int = 4096,
) -> list[tuple[int, int]]:
    """Return merged character ranges, with a total regex deadline and output cap.

    Unicode full case-fold keyword matching preserves original string offsets.
    Input is never interpreted as HTML. Large previews are explicitly bounded.
    """
    if not 1 <= max_chars <= 262144 or not 1 <= max_spans <= 10000:
        raise ValueError("Highlight limits must be 1–262144 characters / 1–10000 spans")
    query.validate()
    text = text[:max_chars]
    patterns = []
    if query.pattern:
        patterns.append((regex.compile(query.pattern), False))
    if query.keywords:
        words = sorted(
            (regex.escape(word) for word in query.keywords if word), key=len, reverse=True
        )
        if words:
            patterns.append(
                (regex.compile("|".join(words), regex.IGNORECASE | regex.FULLCASE), True)
            )
    spans = []
    deadline = time.monotonic() + query.regex_timeout
    for pattern, overlaps in patterns:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Log highlighting exceeded its total deadline")
        for match in pattern.finditer(text, overlapped=overlaps, timeout=remaining):
            if match.start() != match.end():
                spans.append((match.start(), match.end()))
                if len(spans) >= max_spans:
                    break
        if len(spans) >= max_spans:
            break
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


class LogHighlightDelegate(QStyledItemDelegate):
    """Paint at most 8192 characters per visible cell without building HTML.

    Regex timeout/invalid patterns degrade to unhighlighted plain text and expose
    last_error, so delegate paint never raises into Qt's event loop.
    """

    def __init__(self, parent=None, max_display_chars: int = 8192, max_spans: int = 4096):
        super().__init__(parent)
        if not 1 <= max_display_chars <= 262144 or not 1 <= max_spans <= 10000:
            raise ValueError("Invalid log highlight rendering limits")
        self.max_display_chars = max_display_chars
        self.max_spans = max_spans
        self.query = LogQuery()
        self.last_error = ""
        self._failed = False

    def set_query(self, query: LogQuery) -> None:
        query.validate()
        self.query = query
        self.last_error = ""
        self._failed = False

    def display_text(self, text: str) -> str:
        suffix = " … [display preview]" if len(text) > self.max_display_chars else ""
        return text[: self.max_display_chars] + suffix

    def formats(self, text: str) -> list[QTextLayout.FormatRange]:
        if self._failed:
            return []
        try:
            spans = highlight_spans(text, self.query, self.max_display_chars, self.max_spans)
            self.last_error = ""
        except (TimeoutError, ValueError, regex.error) as exc:
            self.last_error = f"Highlight: {type(exc).__name__}: {exc}"
            self._failed = True
            spans = []
        # QTextLayout indexes UTF-16 code units, whereas Python slices codepoints.
        units = [0]
        for character in text:
            units.append(units[-1] + (2 if ord(character) > 0xFFFF else 1))
        output = []
        for start, end in spans:
            item = QTextLayout.FormatRange()
            item.start = units[start]
            item.length = units[end] - units[start]
            item.format = QTextCharFormat()
            item.format.setBackground(QColor("#f3cb64"))
            item.format.setForeground(QColor("#17212b"))
            output.append(item)
        return output

    def paint(self, painter, option, index) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        text = self.display_text(opt.text)
        style = opt.widget.style() if opt.widget is not None else None
        if style is None:
            from PySide6.QtWidgets import QApplication

            style = QApplication.style()
        text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        layout = QTextLayout(text, opt.font)
        text_option = QTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(text_option)
        layout.setFormats(self.formats(text))
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(max(1, text_rect.width()))
        layout.endLayout()
        painter.save()
        painter.setClipRect(text_rect)
        role = (
            QPalette.ColorRole.HighlightedText
            if opt.state & QStyle.StateFlag.State_Selected
            else QPalette.ColorRole.Text
        )
        painter.setPen(opt.palette.color(role))
        y = text_rect.y() + max(0, (text_rect.height() - line.height()) / 2)
        layout.draw(painter, QPointF(text_rect.x(), y))
        painter.restore()

    def sizeHint(self, option, index) -> QSize:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        return QSize(
            min(800, opt.fontMetrics.horizontalAdvance(self.display_text(opt.text))),
            opt.fontMetrics.height() + 8,
        )
