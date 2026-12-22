"""Read-only source viewer that scrolls to a cited line."""

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QTextCursor, QTextFormat
from PySide6.QtWidgets import QPlainTextEdit, QTextEdit


class SourcePane(QPlainTextEdit):
    def __init__(self) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = QFont("Consolas")
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.setFont(font)

    @property
    def current_line(self) -> int:
        """1-indexed line the cursor (and highlight) is on."""
        return self.textCursor().blockNumber() + 1

    def show_file(self, path: Path, line: int) -> None:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            self.setPlainText(f"Cannot open {Path(path).name}: {exc}")
            self.setExtraSelections([])
            return

        self.setPlainText(text)
        block = self.document().findBlockByLineNumber(max(line - 1, 0))
        cursor = QTextCursor(block)
        self.setTextCursor(cursor)
        self.centerCursor()

        highlight = QTextEdit.ExtraSelection()
        highlight.cursor = cursor
        highlight.format.setBackground(QColor("#fff3b0"))
        highlight.format.setForeground(QColor("#000000"))
        highlight.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
        self.setExtraSelections([highlight])
