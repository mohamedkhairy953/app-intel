# App Intel Desktop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A PySide6 desktop window where an analyst picks an analyzed app, asks a question, and reads a text answer with clickable, verified `file:line` citations.

**Architecture:** The window calls the existing `ask_app` directly on a background `QThread` (own DB connection per question). Pure helpers (`render.py`, `worker.run_ask_job`, `db.list_analyzed_versions`, `ask_runtime.build_ask_dependencies`) hold the logic so most of it is testable without Qt. Spec: `docs/superpowers/specs/2026-12-21-desktop-app-design.md`.

**Tech Stack:** Python 3.12+, PySide6, psycopg 3, pytest + pytest-qt (offscreen platform).

**Spec amendments decided while planning:** invalid citations are shown struck through with a warning mark (Qt's Markdown renderer has no reliable colour), not red; only `cli._ask` is refactored onto the shared helper (`_eval` keeps its own copy, out of scope).

**File map**

| File | Responsibility |
|---|---|
| `src/app_intel/ask_runtime.py` (new) | Build the ripgrep searcher + Gemini model from settings; `MissingApiKeyError` |
| `src/app_intel/db.py` (modify) | `list_analyzed_versions` for the pickers |
| `src/app_intel/cli.py` (modify) | `_ask` uses the shared helper |
| `src/app_intel/gui/__init__.py` (new) | Package marker |
| `src/app_intel/gui/render.py` (new) | Citation linking and status line (pure functions) |
| `src/app_intel/gui/worker.py` (new) | `run_ask_job`, `JobResult`, `AskWorker`, `start_in_thread` |
| `src/app_intel/gui/source_pane.py` (new) | Read-only source viewer that scrolls to and highlights a line |
| `src/app_intel/gui/window.py` (new) | `MainWindow` |
| `src/app_intel/gui/app.py` (new) | `main()` entry point |
| `tests/conftest.py` (modify) | Offscreen Qt, `seed_version` fixture |
| `tests/test_ask_runtime.py`, `tests/test_gui_catalog.py`, `tests/test_gui_render.py`, `tests/test_gui_worker.py`, `tests/test_gui_window.py` (new) | Tests |
| `pyproject.toml`, `README.md` (modify) | Dependency, gui script, docs |

---

### Task 1: Dependencies and test scaffolding

**Files:**
- Modify: `pyproject.toml`, `tests/conftest.py`
- Create: `src/app_intel/gui/__init__.py`

- [x] **Step 1: Add PySide6 and pytest-qt**

Run (from `D:\work\app-intel`):
```bash
uv add PySide6
uv add --dev pytest-qt
uv run python -c "import PySide6; print(PySide6.__version__)"
```
Expected: a version number prints. If `uv add PySide6` fails because no wheel exists for the project's Python (3.14), run `uv python pin 3.13` then `uv sync` and retry.

- [x] **Step 2: Register the GUI script**

In `pyproject.toml`, after the `[project.scripts]` table add:
```toml
[project.gui-scripts]
app-intel-gui = "app_intel.gui.app:main"
```

- [x] **Step 3: Create the package marker**

Create `src/app_intel/gui/__init__.py` containing exactly:
```python
"""Desktop interface for Ask."""
```

- [x] **Step 4: Offscreen Qt and the seed fixture**

At the top of `tests/conftest.py`, directly after `import os` and before `import psycopg`, there is nothing to move; add this line right after the imports block (before `TEST_DB_URL`):
```python
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
```
Append this fixture to the end of `tests/conftest.py`:
```python
@pytest.fixture
def seed_version(conn, tmp_path):
    """Factory: insert one app version (plus its source tree) into the test database."""

    def _seed(
        package: str = "com.example.demo",
        version_name: str = "1.0",
        version_code: int = 10,
        sha: str = "abc1234567890def",
        analyzed: bool = True,
    ):
        app_dir = tmp_path / sha
        java = app_dir / "com" / "example" / "demo" / "SyncWorker.java"
        java.parent.mkdir(parents=True, exist_ok=True)
        java.write_text(
            "package com.example.demo;\n"
            "public class SyncWorker {\n"
            "    public void keepAlive() {\n"
            "    }\n"
            "}\n",
            encoding="utf-8",
        )
        conn.execute(
            "INSERT INTO apps (package, title) VALUES (%s, 'Demo') ON CONFLICT (package) DO NOTHING",
            (package,),
        )
        version_id = conn.execute(
            """
            INSERT INTO app_versions (package, version_name, status, apk_sha256, apk_file)
            VALUES (%s, %s, 'acquired', %s, 'ab/demo.apk') RETURNING id
            """,
            (package, version_name, sha),
        ).fetchone()[0]
        if analyzed:
            conn.execute(
                """
                INSERT INTO analyses (version_id, status, apk_package, version_code, version_name,
                                      min_sdk, target_sdk, app_classes, library_classes, source_dir)
                VALUES (%s, 'done', %s, %s, %s, 26, 35, 1, 0, %s)
                """,
                (version_id, package, version_code, version_name, sha),
            )
        conn.commit()
        return app_dir

    return _seed
```

- [x] **Step 5: Verify nothing broke**

Run: `uv run pytest -q`
Expected: `153 passed`.

- [x] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock tests/conftest.py src/app_intel/gui/__init__.py
git commit -m "Add PySide6, pytest-qt and GUI test scaffolding"
```

---

### Task 2: Shared Ask setup helper

**Files:**
- Create: `src/app_intel/ask_runtime.py`, `tests/test_ask_runtime.py`
- Modify: `src/app_intel/cli.py` (`_ask`, around lines 199-212)

- [x] **Step 1: Write the failing test**

Create `tests/test_ask_runtime.py`:
```python
import pytest

from app_intel import ask_runtime
from app_intel.ask_runtime import MissingApiKeyError, build_ask_dependencies
from app_intel.settings import load_settings


def test_missing_key_raises_with_key_file_path(tmp_path):
    settings = load_settings(env={"LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path)
    with pytest.raises(MissingApiKeyError) as exc:
        build_ask_dependencies(settings)
    assert "Gemini API key not found" in str(exc.value)
    assert str(settings.gemini_key_file) in str(exc.value)


def test_builds_searcher_and_model(tmp_path, monkeypatch):
    created = {}

    class FakeModel:
        def __init__(self, key):
            created["key"] = key

    monkeypatch.setattr(ask_runtime, "GeminiAskModel", FakeModel)
    settings = load_settings(
        env={"GEMINI_API_KEY": "k123", "LOCALAPPDATA": str(tmp_path)}, project_dir=tmp_path
    )
    searcher, model = build_ask_dependencies(settings)
    assert created["key"] == "k123"
    assert isinstance(model, FakeModel)
    assert searcher.exe
```

- [x] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_ask_runtime.py -v`
Expected: FAIL, `ModuleNotFoundError: app_intel.ask_runtime`.

- [x] **Step 3: Implement**

Create `src/app_intel/ask_runtime.py`:
```python
"""Build the objects `ask_app` needs from settings. Shared by the CLI and the desktop app."""

import shutil

from app_intel.ask import AskError, GeminiAskModel
from app_intel.search import RipgrepSearcher
from app_intel.settings import Settings


class MissingApiKeyError(AskError):
    """No Gemini API key in the environment or the secrets file."""


def build_ask_dependencies(settings: Settings) -> tuple[RipgrepSearcher, GeminiAskModel]:
    """Return `(searcher, model)`, or raise `MissingApiKeyError` if there is no key."""
    api_key = settings.resolve_gemini_api_key()
    if not api_key:
        raise MissingApiKeyError(
            "Gemini API key not found. Set GEMINI_API_KEY or save it to "
            f"{settings.gemini_key_file}"
        )
    searcher = RipgrepSearcher(shutil.which(settings.rg) or settings.rg)
    return searcher, GeminiAskModel(api_key)
```

- [x] **Step 4: Run it to see it pass**

Run: `uv run pytest tests/test_ask_runtime.py -v`
Expected: 2 passed.

- [x] **Step 5: Move `cli._ask` onto the helper**

In `src/app_intel/cli.py` replace this block at the top of `_ask`:
```python
    api_key = settings.resolve_gemini_api_key()
    if not api_key:
        print(
            "Gemini API key not found. Set GEMINI_API_KEY or save it to "
            f"{settings.gemini_key_file}"
        )
        return 2

    searcher = RipgrepSearcher(shutil.which(settings.rg) or settings.rg)
    model = GeminiAskModel(api_key)
    escalate = None if args.no_escalate
```
with:
```python
    try:
        searcher, model = build_ask_dependencies(settings)
    except MissingApiKeyError as exc:
        print(exc)
        return 2

    escalate = None if args.no_escalate
```
(keep the rest of that last line, `else (args.escalate_model or settings.escalate_model)`, unchanged). Because the block appears twice in `cli.py` (once in `_ask`, once in `_eval`), include the `def _ask(...)` line in the text you replace so it matches once. Add to the imports: `from app_intel.ask_runtime import MissingApiKeyError, build_ask_dependencies`. `_eval` still uses `GeminiAskModel`, `RipgrepSearcher` and `shutil`, so leave those imports.

- [x] **Step 6: Run the whole suite**

Run: `uv run pytest -q`
Expected: all pass (155).

- [x] **Step 7: Commit**

```bash
git add src/app_intel/ask_runtime.py src/app_intel/cli.py tests/test_ask_runtime.py
git commit -m "Share Ask setup between the CLI and the desktop app"
```

---

### Task 3: List analyzed versions for the pickers

**Files:**
- Modify: `src/app_intel/db.py` (append after `resolve_version`)
- Create: `tests/test_gui_catalog.py`

- [x] **Step 1: Write the failing test**

Create `tests/test_gui_catalog.py`:
```python
from app_intel import db


def test_lists_only_finished_analyses_newest_first(conn, seed_version):
    seed_version(package="com.example.demo", version_name="1.0", version_code=10, sha="aaa1111111111111")
    seed_version(package="com.example.demo", version_name="2.0", version_code=20, sha="bbb2222222222222")
    seed_version(package="com.example.demo", version_name="3.0", version_code=30, sha="ccc3333333333333", analyzed=False)
    seed_version(package="com.other.app", version_name="5.1", version_code=51, sha="ddd4444444444444")

    assert db.list_analyzed_versions(conn) == {
        "com.example.demo": ["2.0", "1.0"],
        "com.other.app": ["5.1"],
    }


def test_empty_database_gives_empty_catalog(conn):
    assert db.list_analyzed_versions(conn) == {}
```

- [x] **Step 2: Run it to see it fail**

Run: `uv run pytest tests/test_gui_catalog.py -v`
Expected: FAIL, `AttributeError: module 'app_intel.db' has no attribute 'list_analyzed_versions'`.

- [x] **Step 3: Implement**

Append to `src/app_intel/db.py`:
```python
def list_analyzed_versions(conn: psycopg.Connection) -> dict[str, list[str]]:
    """Map each package with a finished analysis to its version names, newest first."""
    rows = conn.execute(
        """
        SELECT v.package, v.version_name
        FROM app_versions v
        JOIN analyses a ON a.version_id = v.id
        WHERE a.status = 'done'
        ORDER BY v.package, a.version_code DESC NULLS LAST, v.id DESC
        """
    ).fetchall()
    catalog: dict[str, list[str]] = {}
    for package, version_name in rows:
        catalog.setdefault(package, []).append(version_name)
    return catalog
```

- [x] **Step 4: Run it to see it pass**

Run: `uv run pytest tests/test_gui_catalog.py -v`
Expected: 2 passed.

- [x] **Step 5: Commit**

```bash
git add src/app_intel/db.py tests/test_gui_catalog.py
git commit -m "Add list_analyzed_versions for the app pickers"
```

---

### Task 4: Render helpers (citation links and status line)

**Files:**
- Create: `src/app_intel/gui/render.py`, `tests/test_gui_render.py`

- [x] **Step 1: Write the failing tests**

Create `tests/test_gui_render.py`:
```python
from app_intel.ask import AskResult, ToolCallRecord
from app_intel.citations import Citation, CitationReport
from app_intel.gui.render import escape_markdown, link_citations, status_line


def _ok(file, line, end=None):
    return Citation(file=file, line=line, end_line=end, valid=True)


def _bad(file, line, reason="line out of range"):
    return Citation(file=file, line=line, end_line=None, valid=False, reason=reason)


def test_verified_citation_becomes_cite_link():
    report = CitationReport(verified=[_ok("a/B.java", 3)], invalid=[])
    out = link_citations("See `a/B.java:3` now", report, "abc123")
    assert out == "See [`a/B.java:3`](cite:abc123/a/B.java#3) now"


def test_citation_without_backticks_is_linked_too():
    report = CitationReport(verified=[_ok("a/B.java", 3)], invalid=[])
    out = link_citations("See a/B.java:3.", report, "abc123")
    assert out == "See [`a/B.java:3`](cite:abc123/a/B.java#3)."


def test_invalid_citation_is_struck_through():
    report = CitationReport(verified=[], invalid=[_bad("a/B.java", 99)])
    out = link_citations("Look at `a/B.java:99`.", report, "abc123")
    assert out == "Look at ~~`a/B.java:99`~~ ⚠."


def test_range_links_to_first_line_and_longer_label_wins():
    report = CitationReport(verified=[_ok("a/B.java", 1), _ok("a/B.java", 1, 3)], invalid=[])
    out = link_citations("`a/B.java:1-3` and `a/B.java:1`", report, "abc123")
    assert out == (
        "[`a/B.java:1-3`](cite:abc123/a/B.java#1) and [`a/B.java:1`](cite:abc123/a/B.java#1)"
    )


def test_text_without_citations_is_unchanged():
    report = CitationReport(verified=[], invalid=[])
    assert link_citations("nothing here", report, "abc123") == "nothing here"


def test_escape_markdown_neutralises_formatting():
    assert escape_markdown("a *b* `c` #d") == r"a \*b\* \`c\` \#d"


def test_status_line_matches_the_cli_format():
    result = AskResult(
        package="p",
        version_name="1.0",
        question="q",
        answer="a",
        model_used="gemini-2.5-pro",
        escalated=True,
        citations=CitationReport(verified=[_ok("a/B.java", 3)], invalid=[_bad("x.java", 1)]),
        tool_calls=[ToolCallRecord("search_code", {}, "s")],
        input_tokens=1000,
        output_tokens=50,
        estimated_cost_usd=0.01234,
        elapsed_sec=12.34,
    )
    assert status_line(result) == (
        "gemini-2.5-pro (escalated) | 1 tool calls | 2 citations (1 verified, 1 invalid) | "
        "1000 in / 50 out | $0.0123 | 12.3s"
    )
```

- [x] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_gui_render.py -v`
Expected: FAIL, `ModuleNotFoundError: app_intel.gui.render`.

- [x] **Step 3: Implement**

Create `src/app_intel/gui/render.py`:
```python
"""Turn an Ask answer into Markdown for the conversation view. No Qt imports."""

import re

from app_intel.ask import AskResult
from app_intel.citations import CitationReport

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]<>()#+\-.!|~$])")


def escape_markdown(text: str) -> str:
    """Backslash-escape Markdown syntax so user text is shown literally."""
    return _MD_SPECIAL.sub(r"\\\1", text)


def link_citations(answer: str, report: CitationReport, source_dir: str) -> str:
    """Link verified `file:line` citations as `cite:` URLs and strike through invalid ones.

    The link target is `cite:<source_dir>/<file>#<line>` so the window can open the file
    from the sources folder without knowing which app the answer came from.
    """
    citations = {c.label: c for c in [*report.verified, *report.invalid]}
    if not citations:
        return answer

    labels = sorted(citations, key=len, reverse=True)  # longest first: `F.java:1-3` before `F.java:1`
    pattern = re.compile(
        r"`?(?<![A-Za-z0-9_./\\-])(?:" + "|".join(re.escape(label) for label in labels) + r")(?!\d)`?"
    )

    def replace(match: re.Match[str]) -> str:
        label = match.group(0).strip("`")
        citation = citations[label]
        if citation.valid:
            return f"[`{label}`](cite:{source_dir}/{citation.file}#{citation.line})"
        return f"~~`{label}`~~ ⚠"

    return pattern.sub(replace, answer)


def status_line(result: AskResult) -> str:
    """One-line summary, the same facts the CLI prints under an answer."""
    esc_tag = " (escalated)" if result.escalated else ""
    return (
        f"{result.model_used}{esc_tag} | {len(result.tool_calls)} tool calls | "
        f"{result.citations.total} citations ({len(result.citations.verified)} verified, "
        f"{len(result.citations.invalid)} invalid) | "
        f"{result.input_tokens} in / {result.output_tokens} out | "
        f"${result.estimated_cost_usd:.4f} | {result.elapsed_sec:.1f}s"
    )
```

- [x] **Step 4: Run them to see them pass**

Run: `uv run pytest tests/test_gui_render.py -v`
Expected: 7 passed. If the backtick-handling cases fail, the `` `? `` before the lookbehind and after the `(?!\d)` is the part to check against the code above.

- [x] **Step 5: Commit**

```bash
git add src/app_intel/gui/render.py tests/test_gui_render.py
git commit -m "Add citation linking and status line renderers"
```

---

### Task 5: Background worker

**Files:**
- Create: `src/app_intel/gui/worker.py`, `tests/test_gui_worker.py`

- [x] **Step 1: Write the failing tests**

Create `tests/test_gui_worker.py`:
```python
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
```

- [x] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_gui_worker.py -v`
Expected: FAIL, `ModuleNotFoundError: app_intel.gui.worker`.

- [x] **Step 3: Implement**

Create `src/app_intel/gui/worker.py`:
```python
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
```

- [x] **Step 4: Run them to see them pass**

Run: `uv run pytest tests/test_gui_worker.py -v`
Expected: 4 passed. (`from conftest import ...` works because `tests/` has no `__init__.py`, so pytest puts it on `sys.path`.)

- [x] **Step 5: Commit**

```bash
git add src/app_intel/gui/worker.py tests/test_gui_worker.py
git commit -m "Add the background Ask worker"
```

---

### Task 6: Source pane

**Files:**
- Create: `src/app_intel/gui/source_pane.py`, `tests/test_gui_window.py`

- [x] **Step 1: Write the failing tests**

Create `tests/test_gui_window.py`:
```python
from pathlib import Path

from app_intel.gui.source_pane import SourcePane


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
```

- [x] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_gui_window.py -v`
Expected: FAIL, `ModuleNotFoundError: app_intel.gui.source_pane`.

- [x] **Step 3: Implement**

Create `src/app_intel/gui/source_pane.py`:
```python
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
```

- [x] **Step 4: Run them to see them pass**

Run: `uv run pytest tests/test_gui_window.py -v`
Expected: 2 passed.

- [x] **Step 5: Commit**

```bash
git add src/app_intel/gui/source_pane.py tests/test_gui_window.py
git commit -m "Add the source pane"
```

---

### Task 7: Main window

**Files:**
- Create: `src/app_intel/gui/window.py`
- Modify: `tests/test_gui_window.py` (append)

- [x] **Step 1: Append the failing tests**

Replace the import lines at the top of `tests/test_gui_window.py` with:
```python
from pathlib import Path

from conftest import TEST_DB_URL
from PySide6.QtCore import QObject, QUrl, Signal, Slot

from app_intel.ask import AskResult
from app_intel.citations import Citation, CitationReport
from app_intel.gui.source_pane import SourcePane
from app_intel.gui.window import MainWindow
from app_intel.gui.worker import JobResult
from app_intel.settings import load_settings
```
Append to the end of the file:
```python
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
```

- [x] **Step 2: Run them to see them fail**

Run: `uv run pytest tests/test_gui_window.py -v`
Expected: FAIL, `ModuleNotFoundError: app_intel.gui.window`.

- [x] **Step 3: Implement**

Create `src/app_intel/gui/window.py`:
```python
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
```

- [x] **Step 4: Run them to see them pass**

Run: `uv run pytest tests/test_gui_window.py -v`
Expected: 8 passed. If the `href="cite:..."` assertion fails, print `window.chat.toHtml()` and compare. Qt may percent-encode characters in the link; in that case relax the assertion to check `cite:abc1234567890def/com/example/demo/SyncWorker.java` and `#3` separately, and confirm `open_citation` still gets a path that decodes via `url.path()`.

- [x] **Step 5: Commit**

```bash
git add src/app_intel/gui/window.py tests/test_gui_window.py
git commit -m "Add the main window"
```

---

### Task 8: Entry point, docs, final verification

**Files:**
- Create: `src/app_intel/gui/app.py`
- Modify: `README.md`, `docs/superpowers/specs/2026-12-21-desktop-app-design.md`

- [x] **Step 1: Entry point**

Create `src/app_intel/gui/app.py`:
```python
"""Entry point: `app-intel-gui`."""

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from app_intel.gui.window import MainWindow
from app_intel.settings import load_settings


def main(argv: list[str] | None = None) -> int:
    app = QApplication(sys.argv if argv is None else argv)
    # Resolve data/ relative to the repository, not to wherever the app was launched from.
    settings = load_settings(project_dir=Path(__file__).resolve().parents[3])
    window = MainWindow(settings)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
```

- [x] **Step 2: Reinstall so the script exists, and open the window offscreen as a smoke check**

PostgreSQL must be running. Run:
```bash
uv sync
QT_QPA_PLATFORM=offscreen uv run python -c "from pathlib import Path; from PySide6.QtWidgets import QApplication; from app_intel.gui.window import MainWindow; from app_intel.settings import load_settings; a = QApplication([]); w = MainWindow(load_settings(project_dir=Path('.').resolve())); print('apps:', w.package_box.count(), '| notice:', w.notice.text() or 'none')"
```
Expected: `apps: 8 | notice: none`.

- [x] **Step 3: Update the README**

In `README.md`: change the `**Status:**` line to say Discover, Acquire, Analyze, code search, the call graph and Ask (CLI and desktop app) work end to end, with LLM summaries and embeddings next; replace the table row `| Deep index — summaries & embeddings, Ask | Not started |` with
```
| Ask (CLI `ask`, `eval`, and desktop app) | Working |
| Deep index — summaries & embeddings | Not started |
```
and add these lines to the command block under "Running the pilot", before `uv run pytest`:
```
uv run app-intel ask <package> "<question>"          # ask how an app implements something (needs a Gemini key)
uv run app-intel eval                                # score ask against eval/questions.json
uv run app-intel-gui                                 # desktop window for ask: pick an app, type a question
```

- [x] **Step 4: Update the spec to match what was built**

In `docs/superpowers/specs/2026-12-21-desktop-app-design.md` replace the line `  - Invalid citations are shown, flagged in red, never hidden.` with `  - Invalid citations are shown struck through with a warning mark, never hidden.` and add the row `| `source_pane.py` | Read-only source viewer that highlights the cited line. |` after the `window.py` row of the code-layout table.

- [x] **Step 5: Full test run**

Run: `uv run pytest -q`
Expected: all pass (about 175).

- [x] **Step 6: Commit**

```bash
git add src/app_intel/gui/app.py README.md docs/superpowers/specs/2026-12-21-desktop-app-design.md
git commit -m "Add the app-intel-gui entry point and docs"
```

- [x] **Step 7: Real run (needs the Gemini key; spends under $0.50)** — checked offscreen on 2026-12-26, not by eye

Run `uv run app-intel-gui`, pick `org.thoughtcrime.securesms`, ask "Where does Signal configure its CDN hosts?", and confirm: the answer appears, citations are links, clicking one opens the source pane at that line, the status line shows cost. Report anything that looks wrong.
