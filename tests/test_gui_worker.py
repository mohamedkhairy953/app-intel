import pytest
from conftest import TEST_DB_URL

from app_intel.ask import AskError, ModelTurn
from app_intel.gui.worker import AskWorker, JobResult, run_ask_job
from app_intel.search import RipgrepSearcher
from app_intel.settings import load_settings


class ScriptedModel:
    """Answers immediately with one fixed text; no tool calls."""

    def __init__(self, text):
        self.text = text

    def start_session(self, model_name, system_prompt, tool_schemas):
        return {}

    def send(self, session, user_message=None, tool_results=None):
        return ModelTurn(text=self.text, tool_calls=[], input_tokens=10, output_tokens=5)


def _settings(tmp_path):
    return load_settings(
        env={"APP_INTEL_DB": TEST_DB_URL, "APP_INTEL_DATA": str(tmp_path), "LOCALAPPDATA": str(tmp_path)},
        project_dir=tmp_path,
    )


def _deps(text):
    return RipgrepSearcher("rg"), ScriptedModel(text)


def _move_into_sources(tmp_path):
    """`seed_version` writes the tree under tmp_path; Ask reads it from <data>/sources."""
    (tmp_path / "sources").mkdir()
    (tmp_path / "abc1234567890def").rename(tmp_path / "sources" / "abc1234567890def")


def test_run_ask_job_returns_result_and_source_dir(conn, seed_version, tmp_path):
    seed_version()
    _move_into_sources(tmp_path)

    job = run_ask_job(
        _settings(tmp_path),
        "com.example.demo",
        None,
        "How does it keep alive?",
        deps=_deps("It is in `com/example/demo/SyncWorker.java:3`."),
    )

    assert isinstance(job, JobResult)
    assert job.source_dir == "abc1234567890def"
    assert job.result.citations.all_valid


def test_run_ask_job_unknown_app_raises_ask_error(conn, tmp_path):
    with pytest.raises(AskError):
        run_ask_job(_settings(tmp_path), "no.such.app", None, "q", deps=_deps("x"))


def test_worker_emits_failed_on_error(conn, tmp_path, qtbot):
    worker = AskWorker(_settings(tmp_path), "no.such.app", None, "q", deps=_deps("x"))
    with qtbot.waitSignal(worker.failed, timeout=5000) as blocker:
        worker.run()
    assert "no.such.app" in blocker.args[0]


def test_worker_emits_finished_on_success(conn, seed_version, tmp_path, qtbot):
    seed_version()
    _move_into_sources(tmp_path)
    worker = AskWorker(
        _settings(tmp_path),
        "com.example.demo",
        None,
        "q",
        deps=_deps("See `com/example/demo/SyncWorker.java:3`."),
    )
    with qtbot.waitSignal(worker.finished, timeout=5000) as blocker:
        worker.run()
    assert isinstance(blocker.args[0], JobResult)
