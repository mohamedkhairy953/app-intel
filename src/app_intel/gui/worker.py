"""Run one Ask question off the UI thread."""

from dataclasses import dataclass
from typing import Any

import psycopg
from PySide6.QtCore import QObject, QThread, Signal, Slot

from app_intel import db
from app_intel.ask import AskResult, ask_app
from app_intel.ask_runtime import build_ask_dependencies
from app_intel.settings import Settings


@dataclass(frozen=True)
class JobResult:
    """An answer plus the sources folder its citations are relative to."""

    result: AskResult
    source_dir: str


def run_ask_job(
    settings: Settings,
    package: str,
    version_name: str | None,
    question: str,
    *,
    deps: tuple[Any, Any] | None = None,
) -> JobResult:
    """Answer one question on a fresh database connection (psycopg connections are not thread-safe).

    `deps` is `(searcher, model)`; tests pass fakes, the app leaves it `None`.
    """
    searcher, model = deps if deps is not None else build_ask_dependencies(settings)
    with psycopg.connect(settings.database_url) as conn:
        result = ask_app(
            conn,
            settings.sources_dir,
            searcher,
            model,
            package,
            question,
            version_name=version_name,
            model_name=settings.ask_model,
            escalate_model=settings.escalate_model,
            budget_usd=settings.budget_usd,
        )
        version = db.resolve_version(conn, result.package, result.version_name)
    return JobResult(result=result, source_dir=version.source_dir)


class AskWorker(QObject):
    """Runs `run_ask_job` when `run` is called, and reports through signals."""

    finished = Signal(object)  # JobResult
    failed = Signal(str)

    def __init__(
        self,
        settings: Settings,
        package: str,
        version_name: str | None,
        question: str,
        deps: tuple[Any, Any] | None = None,
    ):
        super().__init__()
        self._args = (settings, package, version_name, question)
        self._deps = deps

    @Slot()
    def run(self) -> None:
        try:
            job = run_ask_job(*self._args, deps=self._deps)
        except Exception as exc:  # never let a worker thread die silently
            self.failed.emit(str(exc) or type(exc).__name__)
        else:
            self.finished.emit(job)


def start_in_thread(worker: QObject) -> QThread:
    """Move `worker` to a new thread and start it. Call `thread.quit(); thread.wait()` when done."""
    thread = QThread()
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    thread.start()
    return thread
