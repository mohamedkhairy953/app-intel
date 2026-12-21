from pathlib import Path

from conftest import TEST_DB_URL
from PySide6.QtCore import QObject, QUrl, Signal, Slot

from app_intel.ask import AskResult
from app_intel.citations import Citation, CitationReport
from app_intel.gui.source_pane import SourcePane
from app_intel.gui.window import MainWindow
from app_intel.gui.worker import JobResult
from app_intel.settings import load_settings


def test_source_pane_shows_file_at_line(qtbot, tmp_path: Path):
    f = tmp_path / "Foo.java"
    f.write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    pane = SourcePane()
    qtbot.addWidget(pane)

    pane.show_file(f, 3)

    assert pane.toPlainText().startswith("one")
    assert pane.current_line == 3


def test_source_pane_reports_missing_file(qtbot, tmp_path: Path):
    pane = SourcePane()
    qtbot.addWidget(pane)

    pane.show_file(tmp_path / "Gone.java", 1)

    assert "Cannot open Gone.java" in pane.toPlainText()


def _settings(tmp_path, db_url=TEST_DB_URL):
    return load_settings(
        env={"APP_INTEL_DB": db_url, "APP_INTEL_DATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path)},
        project_dir=tmp_path,
    )


def _job(answer, verified=(), invalid=()):
    result = AskResult(
        package="com.example.demo",
        version_name="1.0",
        question="q",
        answer=answer,
        model_used="gemini-2.5-flash",
        escalated=False,
        citations=CitationReport(verified=list(verified), invalid=list(invalid)),
    )
    return JobResult(result=result, source_dir="abc1234567890def")


def _factory(job=None, error=None):
    """A worker factory whose worker answers instantly with `job` or fails with `error`."""

    class Fake(QObject):
        finished = Signal(object)
        failed = Signal(str)

        def __init__(self, settings, package, version_name, question):
            super().__init__()
            self.asked = (package, version_name, question)

        @Slot()
        def run(self):
            if error:
                self.failed.emit(error)
            else:
                self.finished.emit(job)

    return Fake


def test_pickers_list_analyzed_apps_and_versions(qtbot, conn, seed_version, tmp_path):
    seed_version(version_name="1.0", version_code=10, sha="aaa1111111111111")
    seed_version(version_name="2.0", version_code=20, sha="bbb2222222222222")
    window = MainWindow(_settings(tmp_path), worker_factory=_factory(_job("x")))
    qtbot.addWidget(window)

    assert window.package_box.currentText() == "com.example.demo"
    assert [window.version_box.itemText(i) for i in range(window.version_box.count())] == [
        "Latest",
        "2.0",
        "1.0",
    ]


def test_database_down_shows_notice_and_retry(qtbot, tmp_path):
    window = MainWindow(
        _settings(tmp_path, "postgresql://postgres@localhost:1/none"),
        worker_factory=_factory(_job("x")),
    )
    qtbot.addWidget(window)

    assert "PostgreSQL" in window.notice.text()
    assert not window.retry_button.isHidden()
    assert window.package_box.count() == 0


def test_sending_a_question_shows_answer_with_links(qtbot, conn, seed_version, tmp_path):
    seed_version()
    ok = Citation(file="com/example/demo/SyncWorker.java", line=3, end_line=None, valid=True)
    job = _job("Keep-alive is at `com/example/demo/SyncWorker.java:3`.", verified=[ok])
    window = MainWindow(_settings(tmp_path), worker_factory=_factory(job))
    qtbot.addWidget(window)

    window.input.setPlainText("How does it keep alive?")
    window.send()
    qtbot.waitUntil(lambda: not window.is_busy, timeout=5000)

    html = window.chat.toHtml()
    assert "How does it keep alive" in html
    assert "Keep-alive is at" in html
    assert 'href="cite:abc1234567890def/com/example/demo/SyncWorker.java#3"' in html
    assert window.input.toPlainText() == ""


def test_error_is_shown_inline(qtbot, conn, seed_version, tmp_path):
    seed_version()
    window = MainWindow(_settings(tmp_path), worker_factory=_factory(error="Budget exceeded"))
    qtbot.addWidget(window)

    window.input.setPlainText("anything")
    window.send()
    qtbot.waitUntil(lambda: not window.is_busy, timeout=5000)

    assert "Budget exceeded" in window.chat.toPlainText()


def test_clicking_a_citation_opens_the_source_pane(qtbot, conn, seed_version, tmp_path):
    seed_version()
    sources = tmp_path / "sources"
    sources.mkdir()
    (tmp_path / "abc1234567890def").rename(sources / "abc1234567890def")
    window = MainWindow(_settings(tmp_path), worker_factory=_factory(_job("x")))
    qtbot.addWidget(window)

    window.open_citation(QUrl("cite:abc1234567890def/com/example/demo/SyncWorker.java#3"))

    assert not window.source.isHidden()
    assert "SyncWorker" in window.source.toPlainText()
    assert window.source.current_line == 3


def test_empty_question_is_ignored(qtbot, conn, seed_version, tmp_path):
    seed_version()
    window = MainWindow(_settings(tmp_path), worker_factory=_factory(_job("x")))
    qtbot.addWidget(window)

    window.input.setPlainText("   ")
    window.send()

    assert not window.is_busy
