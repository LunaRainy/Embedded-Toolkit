import pytest
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

from embedded_toolkit.core.logs import LogQuery
from embedded_toolkit.ui.log_views import LogHighlightDelegate, highlight_spans


def test_keyword_and_regex_exact_ranges():
    text = "INFO error code=12 ERROR <script>"
    assert highlight_spans(text, LogQuery(keywords=("error",))) == [(5, 10), (19, 24)]
    assert highlight_spans(text, LogQuery(pattern=r"code=\d+")) == [(11, 18)]
    assert highlight_spans("ababa", LogQuery(keywords=("aba",))) == [(0, 5)]
    assert highlight_spans("error", LogQuery(keywords=("err", "error"))) == [(0, 5)]
    assert highlight_spans("abc", LogQuery(pattern=r"(?=a)")) == []
    assert highlight_spans("", LogQuery()) == []


def test_unicode_full_casefold_and_merged_ranges():
    assert highlight_spans("🙂 Straße STRASSE", LogQuery(keywords=("strasse",))) == [
        (2, 8),
        (9, 16),
    ]
    assert highlight_spans("中文错误", LogQuery(keywords=("错误",), pattern="中文")) == [(0, 4)]


def test_range_and_text_limits():
    assert highlight_spans("a a a a", LogQuery(keywords=("a",)), max_spans=2) == [(0, 1), (2, 3)]
    assert highlight_spans("prefix needle", LogQuery(keywords=("needle",)), max_chars=6) == []
    for kwargs in ({"max_chars": 0}, {"max_spans": 0}, {"max_spans": 10001}):
        with pytest.raises(ValueError):
            highlight_spans("text", LogQuery(), **kwargs)


def test_pathological_regex_has_deadline():
    with pytest.raises(TimeoutError):
        highlight_spans("a" * 50000 + "!", LogQuery(pattern="(a+)+$", regex_timeout=0.001))


def test_delegate_utf16_ranges_and_plain_text(qtbot):
    table = QTableWidget(2, 1)
    qtbot.addWidget(table)
    table.setItem(0, 0, QTableWidgetItem("🙂 error <b>unsafe</b>"))
    table.setItem(1, 0, QTableWidgetItem(""))
    delegate = LogHighlightDelegate(table)
    delegate.set_query(LogQuery(keywords=("error", "<b>")))
    ranges = delegate.formats("🙂 error <b>unsafe</b>")
    assert [(item.start, item.length) for item in ranges] == [(3, 5), (9, 3)]
    assert [(item.start, item.length) for item in delegate.formats("😀error")] == [(2, 5)]
    delegate.set_query(LogQuery(keywords=("😀err", "ss")))
    ranges = delegate.formats("😀error ß")
    assert [(item.start, item.length) for item in ranges] == [(0, 5), (8, 1)]
    delegate.set_query(LogQuery(keywords=("error", "<b>")))
    table.setItemDelegateForColumn(0, delegate)
    table.resize(500, 160)
    table.show()
    qtbot.waitExposed(table)
    pixmap = QPixmap(table.size())
    table.render(pixmap)
    assert not pixmap.isNull()
    assert table.item(0, 0).text() == "🙂 error <b>unsafe</b>"
    assert delegate.last_error == ""


def test_delegate_preserves_model_text_beyond_render_budget(qtbot):
    table = QTableWidget(1, 1)
    qtbot.addWidget(table)
    text = "safe " * 3000 + "<script>literal</script>"
    table.setItem(0, 0, QTableWidgetItem(text))
    delegate = LogHighlightDelegate(table)
    delegate.set_query(LogQuery(keywords=("safe",)))
    table.setItemDelegate(delegate)
    assert len(delegate.display_text(text)) < len(text)
    assert delegate.display_text(text).endswith("[display preview]")
    assert table.item(0, 0).text() == text


def test_delegate_degrades_once_on_regex_timeout(qtbot):
    table = QTableWidget()
    qtbot.addWidget(table)
    delegate = LogHighlightDelegate(table)
    delegate.set_query(LogQuery(pattern="(a+)+$", regex_timeout=0.001))
    assert delegate.formats("a" * 8191 + "!") == []
    assert "TimeoutError" in delegate.last_error
    assert delegate.formats("a") == []
    delegate.set_query(LogQuery(keywords=("safe",)))
    assert len(delegate.formats("safe")) == 1
    assert delegate.last_error == ""
    assert "display preview" in delegate.display_text("a" * 10000)


def test_invalid_delegate_limits_and_query(qtbot):
    with pytest.raises(ValueError):
        LogHighlightDelegate(max_display_chars=0)
    delegate = LogHighlightDelegate()
    with pytest.raises(ValueError):
        delegate.set_query(LogQuery(operator="INVALID"))
