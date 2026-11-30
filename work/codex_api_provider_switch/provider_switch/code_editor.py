"""Plain-text configuration editor with a non-editable line-number gutter."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QPlainTextEdit, QWidget


class LineNumberArea(QWidget):
    def __init__(self, editor: "CodeEditor") -> None:
        super().__init__(editor)
        self.editor = editor
        self.setObjectName("lineNumbers")
        self.setAccessibleName("行号")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def sizeHint(self) -> QSize:
        return QSize(self.editor.line_number_width(), 0)

    def paintEvent(self, event) -> None:
        self.editor.paint_line_numbers(event)


class CodeEditor(QPlainTextEdit):
    """Line numbers belong to a sibling widget, never the document text."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.line_number_area = LineNumberArea(self)
        self.blockCountChanged.connect(self.update_line_number_width)
        self.updateRequest.connect(self.update_line_numbers)
        self.cursorPositionChanged.connect(self.line_number_area.update)
        self.update_line_number_width()

    def line_number_width(self) -> int:
        digits = max(2, len(str(self.blockCount())))
        return 16 + self.fontMetrics().horizontalAdvance("9") * digits

    def update_line_number_width(self, *_args) -> None:
        self.setViewportMargins(self.line_number_width(), 0, 0, 0)
        self._position_line_numbers()
        self.line_number_area.update()

    def _position_line_numbers(self) -> None:
        viewport = self.viewport().geometry()
        width = self.line_number_width()
        self.line_number_area.setGeometry(
            QRect(viewport.left() - width, viewport.top(), width, viewport.height())
        )

    def update_line_numbers(self, rect: QRect, dy: int) -> None:
        if dy:
            self.line_number_area.scroll(0, dy)
        else:
            self.line_number_area.update(0, rect.y(), self.line_number_width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self.update_line_number_width()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_line_numbers()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if hasattr(self, "line_number_area") and event.type() in {QEvent.FontChange, QEvent.StyleChange}:
            self.update_line_number_width()

    def visible_line_numbers(self) -> list[tuple[int, int, int]]:
        result: list[tuple[int, int, int]] = []
        block = self.firstVisibleBlock()
        while block.isValid():
            top = self.blockBoundingGeometry(block).translated(self.contentOffset()).top()
            height = self.blockBoundingRect(block).height()
            if top > self.viewport().height():
                break
            if block.isVisible() and top + height >= 0:
                result.append((block.blockNumber() + 1, round(top), round(height)))
            block = block.next()
        return result

    def paint_line_numbers(self, event) -> None:
        painter = QPainter(self.line_number_area)
        painter.setClipRect(event.rect())
        painter.fillRect(event.rect(), QColor("#202c35"))
        painter.setFont(self.font())
        current = self.textCursor().blockNumber() + 1
        for line, top, height in self.visible_line_numbers():
            if line == current:
                painter.fillRect(0, top, self.line_number_width(), height, QColor("#31434f"))
            painter.setPen(QColor("#d9e7ee") if line == current else QColor("#83959f"))
            painter.drawText(0, top, self.line_number_width() - 8, height,
                             Qt.AlignRight | Qt.AlignVCenter, str(line))
