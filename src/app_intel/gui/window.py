"""The main window: pickers, conversation, question box, source pane."""

from collections.abc import Callable

import psycopg
from PySide6.QtCore import Qt, QUrl, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app_intel import db
from app_intel.gui.render import escape_markdown, link_citations, status_line
from app_intel.gui.source_pane import SourcePane
from app_intel.gui.worker import AskWorker, JobResult, start_in_thread
from app_intel.settings import Settings

DB_DOWN_NOTICE = "Database not reachable. Start PostgreSQL, then press Retry."


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, worker_factory: Callable[..., object] = AskWorker):
        super().__init__()
        self.settings = settings
        self._worker_factory = worker_factory
        self._chunks: list[str] = []
        self._thread = None
        self._worker = None
        self._catalog: dict[str, list[str]] = {}

        self.setWindowTitle("App Intel")
        self.resize(1200, 800)

        self.package_box = QComboBox()
        self.package_box.setMinimumWidth(320)
        self.version_box = QComboBox()
        self.version_box.setMinimumWidth(160)
        self.retry_button = QPushButton("Retry")
        self.notice = QLabel()
        self.notice.setStyleSheet("color: #b00020;")

        top = QHBoxLayout()
        top.addWidget(QLabel("App:"))
        top.addWidget(self.package_box)
        top.addWidget(QLabel("Version:"))
        top.addWidget(self.version_box)
        top.addWidget(self.notice, 1)
        top.addWidget(self.retry_button)

        self.chat = QTextBrowser()
        self.chat.setOpenLinks(False)
        self.chat.setOpenExternalLinks(False)
        self.chat.anchorClicked.connect(self.open_citation)
        self.source = SourcePane()
        self.source.hide()
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.chat)
        splitter.addWidget(self.source)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Ask how this app implements something…  (Ctrl+Enter to send)")
        self.input.setFixedHeight(90)
        self.send_button = QPushButton("Ask")
        self.status = QLabel("")
        bottom = QHBoxLayout()
        bottom.addWidget(self.input, 1)
        bottom.addWidget(self.send_button)

        layout = QVBoxLayout()
        layout.addLayout(top)
        layout.addWidget(splitter, 1)
        layout.addLayout(bottom)
        layout.addWidget(self.status)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)

        self.package_box.currentTextChanged.connect(self._fill_versions)
        self.retry_button.clicked.connect(self.refresh_catalog)
        self.send_button.clicked.connect(self.send)
        for keys in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(keys), self.input, activated=self.send)

        self.refresh_catalog()

    @property
    def is_busy(self) -> bool:
        return self._thread is not None

    # --- pickers -------------------------------------------------------

    @Slot()
    def refresh_catalog(self) -> None:
        try:
            with psycopg.connect(self.settings.database_url, connect_timeout=3) as conn:
                self._catalog = db.list_analyzed_versions(conn)
        except psycopg.Error:
            self._catalog = {}
            self.notice.setText(DB_DOWN_NOTICE)
            self.retry_button.show()
        else:
            self.notice.setText("" if self._catalog else "No analyzed apps yet. Run: app-intel analyze")
            self.retry_button.setVisible(not self._catalog)

        self.package_box.blockSignals(True)
        self.package_box.clear()
        self.package_box.addItems(sorted(self._catalog))
        self.package_box.blockSignals(False)
        self._fill_versions(self.package_box.currentText())

    def _fill_versions(self, package: str) -> None:
        self.version_box.clear()
        if not package:
            return
        self.version_box.addItem("Latest", None)
        for version in self._catalog.get(package, []):
            self.version_box.addItem(version, version)

    # --- asking --------------------------------------------------------

    @Slot()
    def send(self) -> None:
        question = self.input.toPlainText().strip()
        package = self.package_box.currentText()
        if not question or not package or self.is_busy:
            return
        version = self.version_box.currentData()

        label = package if version is None else f"{package} {version}"
        self._append(f"**You** ({escape_markdown(label)}):\n\n{escape_markdown(question)}")
        self.input.clear()
        self._set_busy(True)

        worker = self._worker_factory(self.settings, package, version, question)
        worker.finished.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        self._worker = worker
        self._thread = start_in_thread(worker)

    def _on_finished(self, job: JobResult) -> None:
        result = job.result
        body = link_citations(result.answer, result.citations, job.source_dir)
        parts = [f"**Answer** ({escape_markdown(result.package)} {escape_markdown(result.version_name)}):", body]
        for bad in result.citations.invalid:
            parts.append(f"⚠ invalid citation: `{bad.label}` ({escape_markdown(bad.reason or 'unknown')})")
        parts.append(f"`{status_line(result)}`")
        self._append("\n\n".join(parts))
        self.status.setText(status_line(result))
        self._idle()

    def _on_failed(self, message: str) -> None:
        self._append(f"**Error:** {escape_markdown(message)}")
        self.status.setText("")
        self._idle()

    def _idle(self) -> None:
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
        if self._worker is not None:
            self._worker.deleteLater()
        self._thread = None
        self._worker = None
        self._set_busy(False)

    def _set_busy(self, busy: bool) -> None:
        self.input.setEnabled(not busy)
        self.send_button.setEnabled(not busy)
        if busy:
            self.status.setText("Working… (this can take up to a minute)")

    def _append(self, markdown: str) -> None:
        self._chunks.append(markdown)
        self.chat.setMarkdown("\n\n---\n\n".join(self._chunks))
        bar = self.chat.verticalScrollBar()
        bar.setValue(bar.maximum())

    # --- citations -----------------------------------------------------

    @Slot(QUrl)
    def open_citation(self, url: QUrl) -> None:
        if url.scheme() != "cite":
            return
        path = self.settings.sources_dir / url.path()
        try:
            line = int(url.fragment())
        except ValueError:
            line = 1
        self.source.show()
        self.source.show_file(path, line)

    def closeEvent(self, event) -> None:
        if self._thread is not None:
            self._thread.terminate()
            self._thread.wait(1000)
        super().closeEvent(event)
