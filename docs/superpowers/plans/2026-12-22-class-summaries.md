# Class Summaries and Semantic Search Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Summarize the app's meaningful source files with an LLM, embed the summaries locally, and give Ask a `semantic_search` tool.

**Architecture:** `summarize.py` selects and condenses files, packs them into batched requests, asks the model for JSON, stores rows in `class_summaries`, then embeds them. `embeddings.py` hides fastembed behind an `Embedder` protocol. `semantic.py` queries the pgvector column. `AppToolbox` exposes the query as the `semantic_search` tool. Spec: `docs/superpowers/specs/2026-12-22-class-summaries-design.md`. Deviation from the spec: no HNSW index. An exact scan over at most ~60k rows is fast enough, and an HNSW index combined with a `version_id` filter can return too few rows.

**Tech Stack:** Python 3.14, psycopg 3, PostgreSQL 16 + pgvector 0.8.6, fastembed (`BAAI/bge-small-en-v1.5`, 384 dims), pytest.

**Conventions:** Run tests with `uv run pytest -q`. PostgreSQL must be running (see memory `pilot-local-tooling`). Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Use the Write/Edit tools for files containing backslashes.

---

## File structure

- Create `src/app_intel/embeddings.py`: `Embedder` protocol, `FastEmbedEmbedder`, `default_embedder()`, `vector_literal()`.
- Create `src/app_intel/summarize.py`: selection, condensing, packing, prompt/parse, `summarize_version`, `estimate`, `embed_pending`.
- Create `src/app_intel/semantic.py`: `count_summaries`, `semantic_search`.
- Modify `src/app_intel/schema.sql`: `vector` extension and `class_summaries`.
- Modify `src/app_intel/ask.py`: `semantic_search` tool, `embedder` plumbing, prompt line, Gemini empty-tools fix.
- Modify `src/app_intel/cli.py`: `summarize` command.
- Modify `README.md`, `pyproject.toml` (via `uv add`).
- Tests: `tests/test_embeddings.py`, `tests/test_summarize.py`, `tests/test_semantic.py`, additions to `tests/test_ask.py`, `tests/conftest.py` (fake embedder fixture).

---

### Task 1: Dependency, schema, embeddings module

**Files:**
- Modify: `pyproject.toml` (through `uv add`), `src/app_intel/schema.sql`, `tests/conftest.py`
- Create: `src/app_intel/embeddings.py`, `tests/test_embeddings.py`

- [x] **Step 1: Add the dependency**

Run: `uv add fastembed`
Expected: `fastembed` appears under `dependencies` in `pyproject.toml`.

- [x] **Step 2: Write the failing test** (`tests/test_embeddings.py`)

```python
from app_intel.embeddings import EMBEDDING_DIM, vector_literal


def test_vector_literal_formats_a_pgvector_value():
    assert vector_literal([0.5, 1.0, -2.0]) == "[0.500000,1.000000,-2.000000]"


def test_fake_embedder_is_deterministic_and_sized(fake_embedder):
    a, b = fake_embedder.embed(["token refresh logic", "token refresh logic"])
    assert a == b
    assert len(a) == EMBEDDING_DIM


def test_fake_embedder_ranks_shared_words_higher(fake_embedder):
    query, near, far = fake_embedder.embed(
        ["otp code generator", "generates otp code values", "renders the settings screen"]
    )
    dot = lambda x, y: sum(p * q for p, q in zip(x, y))
    assert dot(query, near) > dot(query, far)
```

- [x] **Step 3: Add the fake embedder fixture** (append to `tests/conftest.py`)

```python
@pytest.fixture
def fake_embedder():
    """Deterministic bag-of-words embedder so tests never load the real model."""
    import re
    import zlib

    from app_intel.embeddings import EMBEDDING_DIM

    class FakeEmbedder:
        def embed(self, texts):
            out = []
            for text in texts:
                vec = [0.0] * EMBEDDING_DIM
                for word in re.findall(r"[a-z]+", text.lower()):
                    vec[zlib.crc32(word.encode()) % EMBEDDING_DIM] += 1.0
                norm = sum(x * x for x in vec) ** 0.5 or 1.0
                out.append([x / norm for x in vec])
            return out

    return FakeEmbedder()
```

- [x] **Step 4: Run to verify it fails**

Run: `uv run pytest tests/test_embeddings.py -q`
Expected: FAIL (`ModuleNotFoundError: app_intel.embeddings`).

- [x] **Step 5: Implement** (`src/app_intel/embeddings.py`)

```python
"""Text embeddings for semantic search. The real model runs locally; tests inject a fake."""

from functools import lru_cache
from typing import Protocol

EMBEDDING_DIM = 384
MODEL_NAME = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one `EMBEDDING_DIM`-sized vector per text."""


class FastEmbedEmbedder:
    """fastembed (ONNX, CPU) wrapper. The model downloads once on first use."""

    def __init__(self, model_name: str = MODEL_NAME):
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise RuntimeError("fastembed is not installed. Run: uv sync") from exc
        try:
            self._model = TextEmbedding(model_name=model_name)
        except Exception as exc:
            raise RuntimeError(f"Could not load embedding model {model_name}: {exc}") from exc

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[float(x) for x in vec] for vec in self._model.embed(texts)]


@lru_cache(maxsize=1)
def default_embedder() -> Embedder:
    return FastEmbedEmbedder()


def vector_literal(vec: list[float]) -> str:
    """Format a vector as a pgvector text literal, for use with `%s::vector`."""
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
```

- [x] **Step 6: Add the schema** (append to `src/app_intel/schema.sql`)

```sql
-- Tier 2: LLM summaries of meaningful source files, with local embeddings for semantic search.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS class_summaries (
    version_id     bigint NOT NULL REFERENCES app_versions (id) ON DELETE CASCADE,
    file           text NOT NULL,
    class_name     text NOT NULL,
    suggested_name text NOT NULL,
    summary        text NOT NULL,
    model          text NOT NULL,
    embedding      vector(384),
    created_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (version_id, file)
);
```

- [x] **Step 7: Run tests**

Run: `uv run pytest -q`
Expected: all pass (the schema change is exercised by every `conn` fixture).

- [x] **Step 8: Commit**

```bash
git add pyproject.toml uv.lock src/app_intel/embeddings.py src/app_intel/schema.sql tests/conftest.py tests/test_embeddings.py
git commit -m "Add class_summaries table and the embeddings module"
```

---

### Task 2: File selection, filtering and condensing

**Files:**
- Create: `src/app_intel/summarize.py`, `tests/test_summarize.py`

- [x] **Step 1: Write the failing tests** (`tests/test_summarize.py`)

```python
from app_intel import db
from app_intel.summarize import (
    MAX_SEND_CHARS,
    condense,
    is_generated,
    select_files,
)


def big(name: str, extra: str = "") -> str:
    body = "".join(f"    int field{i} = {i};\n" for i in range(40))
    return f"package p;\npublic class {name} {{\n{body}{extra}}}\n"


def add_class(conn, version_id, app_dir, class_name, file, text):
    path = app_dir / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    conn.execute(
        "INSERT INTO classes (version_id, name, file) VALUES (%s, %s, %s)",
        (version_id, class_name, file),
    )
    conn.commit()


def test_is_generated():
    assert is_generated("com.x.R", "com/x/R.java")
    assert is_generated("com.x.R$id", "com/x/R.java")
    assert is_generated("com.x.BuildConfig", "com/x/BuildConfig.java")
    assert is_generated("com.x.FooBinding", "com/x/FooBinding.java")
    assert is_generated("com.x.FooFragmentDirections", "com/x/FooFragmentDirections.java")
    assert is_generated("com.x.FooArgs", "com/x/FooArgs.java")
    assert is_generated("com.x.Thing", "com/x/databinding/Thing.java")
    assert not is_generated("com.x.TokenManager", "com/x/TokenManager.java")
    assert not is_generated("a.b.c", "a/b/c.java")


def test_condense_leaves_short_text_alone():
    assert condense("short") == "short"


def test_condense_trims_long_text_and_keeps_late_signatures():
    head = "x" * 5000
    tail = "    public void lateMethod(int a) {\n        doStuff();\n    }\n" + "y" * 3000
    out = condense(head + "\n" + tail)
    assert len(out) <= MAX_SEND_CHARS
    assert out.startswith("x" * 100)
    assert "lateMethod(int a)" in out
    assert "truncated" in out


def test_select_files_filters_and_skips_summarized(conn, seed_version, tmp_path):
    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    add_class(conn, version.version_id, app_dir, "a.b.c", "a/b/c.java", big("c"))
    add_class(conn, version.version_id, app_dir, "a.b.c$d", "a/b/c.java", big("c"))  # same file
    add_class(conn, version.version_id, app_dir, "a.b.tiny", "a/b/tiny.java", "class tiny {}\n")
    add_class(conn, version.version_id, app_dir, "a.b.R", "a/b/R.java", big("R"))
    add_class(conn, version.version_id, app_dir, "a.b.done", "a/b/done.java", big("done"))
    conn.execute(
        "INSERT INTO class_summaries (version_id, file, class_name, suggested_name, summary, model)"
        " VALUES (%s, 'a/b/done.java', 'a.b.done', 'Done', 'did it', 'm')",
        (version.version_id,),
    )
    conn.commit()

    jobs, stats = select_files(conn, app_dir, version.version_id)

    assert [j.file for j in jobs] == ["a/b/c.java"]
    assert jobs[0].class_name == "a.b.c"
    assert stats.generated == 1
    assert stats.too_small == 1
    assert stats.already_done == 1
```

- [x] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_summarize.py -q`
Expected: FAIL (`ModuleNotFoundError: app_intel.summarize`).

- [x] **Step 3: Implement** (`src/app_intel/summarize.py`, first part)

```python
"""Summarize an app's meaningful source files with an LLM, then embed the summaries."""

import re
from dataclasses import dataclass
from pathlib import Path

import psycopg

MIN_CHARS = 500
MIN_LINES = 15
MAX_SEND_CHARS = 6000
HEAD_CHARS = 4500
PACK_CHARS = 12000

_GENERATED_SUFFIXES = ("Binding", "Directions", "Args")
_SIGNATURE_RE = re.compile(
    r"^\s*(?:public|protected|private|static|final|abstract|synchronized)[^;=]*\)\s*(?:throws [\w., ]+)?\{?\s*$",
    re.MULTILINE,
)
_TRUNCATION_MARK = "\n// ... truncated; remaining method signatures:\n"


@dataclass(frozen=True)
class FileJob:
    file: str
    class_name: str
    text: str


@dataclass
class SelectionStats:
    generated: int = 0
    too_small: int = 0
    missing: int = 0
    already_done: int = 0


def is_generated(class_name: str, file: str) -> bool:
    outer = class_name.rsplit(".", 1)[-1].split("$")[0]
    if outer in ("R", "BuildConfig") or outer.endswith(_GENERATED_SUFFIXES):
        return True
    return "/databinding/" in "/" + file.replace("\\", "/")


def condense(text: str) -> str:
    """Keep the first `HEAD_CHARS`, then as many later method signatures as fit."""
    if len(text) <= MAX_SEND_CHARS:
        return text
    head = text[:HEAD_CHARS]
    room = MAX_SEND_CHARS - len(head) - len(_TRUNCATION_MARK)
    signatures: list[str] = []
    for match in _SIGNATURE_RE.finditer(text, HEAD_CHARS):
        line = match.group(0).strip()
        if room < len(line) + 1:
            break
        signatures.append(line)
        room -= len(line) + 1
    return head + _TRUNCATION_MARK + "\n".join(signatures)


def select_files(
    conn: psycopg.Connection, app_dir: Path, version_id: int
) -> tuple[list[FileJob], SelectionStats]:
    """Return the files worth summarizing for one version, skipping ones already summarized."""
    stats = SelectionStats()
    rows = conn.execute(
        """
        SELECT DISTINCT ON (c.file) c.file, c.name,
               EXISTS (SELECT 1 FROM class_summaries s
                       WHERE s.version_id = c.version_id AND s.file = c.file)
        FROM classes c
        WHERE c.version_id = %s
        ORDER BY c.file, length(c.name), c.name
        """,
        (version_id,),
    ).fetchall()
    jobs: list[FileJob] = []
    for file, class_name, done in rows:
        if done:
            stats.already_done += 1
            continue
        if is_generated(class_name, file):
            stats.generated += 1
            continue
        path = Path(app_dir) / file
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            stats.missing += 1
            continue
        if len(text) < MIN_CHARS or text.count("\n") + 1 < MIN_LINES:
            stats.too_small += 1
            continue
        jobs.append(FileJob(file=file, class_name=class_name, text=condense(text)))
    return jobs, stats
```

- [x] **Step 4: Run tests**

Run: `uv run pytest tests/test_summarize.py -q`
Expected: 4 passed.

- [x] **Step 5: Commit**

```bash
git add src/app_intel/summarize.py tests/test_summarize.py
git commit -m "Select and condense the source files worth summarizing"
```

---

### Task 3: Packing, prompt and reply parsing

**Files:**
- Modify: `src/app_intel/summarize.py`, `tests/test_summarize.py`

- [x] **Step 1: Write the failing tests** (append to `tests/test_summarize.py`)

```python
from app_intel.summarize import FileJob, build_prompt, pack, parse_reply


def job(file, size=100):
    return FileJob(file=file, class_name=file.replace("/", ".").removesuffix(".java"), text="x" * size)


def test_pack_groups_files_up_to_the_character_limit():
    jobs = [job("a.java", 5000), job("b.java", 5000), job("c.java", 5000), job("d.java", 100)]
    batches = pack(jobs, max_chars=12000)
    assert [[j.file for j in b] for b in batches] == [["a.java", "b.java"], ["c.java", "d.java"]]


def test_pack_puts_an_oversized_file_in_its_own_batch():
    batches = pack([job("big.java", 20000), job("s.java", 10)], max_chars=12000)
    assert [[j.file for j in b] for b in batches] == [["big.java"], ["s.java"]]


def test_build_prompt_lists_every_file():
    prompt = build_prompt([job("a/b.java"), job("c/d.java")])
    assert "=== FILE: a/b.java ===" in prompt
    assert "=== FILE: c/d.java ===" in prompt
    assert "JSON array" in prompt


def test_parse_reply_reads_plain_and_fenced_json():
    expected = {"a.java", "b.java"}
    plain = '[{"file": "a.java", "suggested_name": "Alpha", "summary": "Does A."}]'
    fenced = "```json\n" + plain + "\n```"
    assert parse_reply(plain, expected) == {"a.java": ("Alpha", "Does A.")}
    assert parse_reply(fenced, expected) == {"a.java": ("Alpha", "Does A.")}


def test_parse_reply_drops_unknown_files_and_empty_fields_and_junk():
    expected = {"a.java"}
    reply = (
        '[{"file": "zzz.java", "suggested_name": "Z", "summary": "no"},'
        ' {"file": "a.java", "suggested_name": "", "summary": "x"}]'
    )
    assert parse_reply(reply, expected) == {}
    assert parse_reply("not json at all", expected) == {}
    assert parse_reply("", expected) == {}
```

- [x] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_summarize.py -q`
Expected: FAIL (`ImportError: cannot import name 'pack'`).

- [x] **Step 3: Implement** (append to `src/app_intel/summarize.py`; add `import json` at the top imports)

```python
SYSTEM_PROMPT = (
    "You are an Android reverse-engineering assistant. You read decompiled Java files whose "
    "names may be obfuscated and describe what each one does, so engineers can search the "
    "code by meaning."
)


def pack(jobs: list[FileJob], max_chars: int = PACK_CHARS) -> list[list[FileJob]]:
    """Group files into batches whose combined text stays near `max_chars`."""
    batches: list[list[FileJob]] = []
    current: list[FileJob] = []
    size = 0
    for item in jobs:
        if current and size + len(item.text) > max_chars:
            batches.append(current)
            current, size = [], 0
        current.append(item)
        size += len(item.text)
    if current:
        batches.append(current)
    return batches


def build_prompt(batch: list[FileJob]) -> str:
    parts = [
        "Describe each Java file below. Reply with ONLY a JSON array, one object per file, "
        'in this shape: [{"file": "<path exactly as given>", "suggested_name": "<a readable '
        'class name for what it does, e.g. TotpCodeGenerator>", "summary": "<1-2 sentences: '
        'what it does and its role in the app>"}]. No other text.',
        "",
    ]
    for item in batch:
        parts.append(f"=== FILE: {item.file} ===")
        parts.append(item.text)
        parts.append("")
    return "\n".join(parts)


def parse_reply(text: str, expected: set[str]) -> dict[str, tuple[str, str]]:
    """Return `{file: (suggested_name, summary)}` for the valid entries in a model reply."""
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return {}
    out: dict[str, tuple[str, str]] = {}
    if not isinstance(data, list):
        return out
    for entry in data:
        if not isinstance(entry, dict):
            continue
        file = entry.get("file")
        name = entry.get("suggested_name")
        summary = entry.get("summary")
        if file in expected and isinstance(name, str) and isinstance(summary, str):
            name, summary = name.strip(), summary.strip()
            if name and summary:
                out[file] = (name[:120], summary[:600])
    return out
```

- [x] **Step 4: Run tests**

Run: `uv run pytest tests/test_summarize.py -q`
Expected: 9 passed.

- [x] **Step 5: Commit**

```bash
git add src/app_intel/summarize.py tests/test_summarize.py
git commit -m "Pack files into batches and parse model replies"
```

---

### Task 4: summarize_version, embed_pending and estimate

**Files:**
- Modify: `src/app_intel/summarize.py`, `tests/test_summarize.py`

- [x] **Step 1: Write the failing tests** (append to `tests/test_summarize.py`)

```python
import json
import re

import pytest

from app_intel.ask import AskError, ModelTurn
from app_intel.summarize import embed_pending, estimate, summarize_version


class FakeSummaryModel:
    """Replies with valid JSON for every file in the prompt, except those in `skip`."""

    def __init__(self, skip=(), fail=False):
        self.skip = set(skip)
        self.fail = fail
        self.calls = []

    def start_session(self, model_name, system_prompt, tool_schemas):
        assert tool_schemas == []
        return {"model": model_name}

    def send(self, session, user_message=None, tool_results=None):
        if self.fail:
            raise AskError("boom")
        files = re.findall(r"=== FILE: (.+?) ===", user_message)
        self.calls.append(files)
        entries = [
            {"file": f, "suggested_name": f"Name{i}", "summary": f"Does thing {f}."}
            for i, f in enumerate(files)
            if f not in self.skip or len(files) == 1
        ]
        return ModelTurn(text=json.dumps(entries), tool_calls=[], input_tokens=1000, output_tokens=100)


def seed_three(conn, seed_version):
    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    for name in ("a.b.one", "a.b.two", "a.b.three"):
        file = name.replace(".", "/") + ".java"
        add_class(conn, version.version_id, app_dir, name, file, big(name))
    return app_dir, version


def test_summarize_version_stores_embeds_and_records_usage(conn, seed_version, tmp_path, fake_embedder):
    app_dir, version = seed_three(conn, seed_version)
    model = FakeSummaryModel()

    report = summarize_version(
        conn, tmp_path, model, version, model_name="gemini-3.5-flash-lite", embedder=fake_embedder
    )

    assert report.summarized == 3
    assert report.failed == 0
    assert report.embedded == 3
    rows = conn.execute(
        "SELECT file, suggested_name, summary, embedding IS NOT NULL FROM class_summaries ORDER BY file"
    ).fetchall()
    assert len(rows) == 3 and all(r[3] for r in rows)
    usage = conn.execute("SELECT kind, package, model FROM llm_usage").fetchall()
    assert usage and all(u == ("summarize", "com.example.demo", "gemini-3.5-flash-lite") for u in usage)
    assert report.cost_usd > 0


def test_summarize_version_is_resumable(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    summarize_version(conn, tmp_path, FakeSummaryModel(), version, model_name="m", embedder=fake_embedder)
    model = FakeSummaryModel()
    report = summarize_version(conn, tmp_path, model, version, model_name="m", embedder=fake_embedder)
    assert report.summarized == 0
    assert model.calls == []


def test_missing_files_in_a_batch_are_retried_individually(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    model = FakeSummaryModel(skip={"a/b/two.java"})

    report = summarize_version(conn, tmp_path, model, version, model_name="m", embedder=fake_embedder)

    assert report.summarized == 3
    assert ["a/b/two.java"] in model.calls  # the retry


def test_model_errors_count_as_failures_and_stop_the_run(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    report = summarize_version(
        conn, tmp_path, FakeSummaryModel(fail=True), version, model_name="m", embedder=fake_embedder
    )
    assert report.summarized == 0
    assert report.failed == 3
    assert "boom" in report.error


def test_summarize_version_stops_when_the_budget_is_spent(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    conn.execute(
        "INSERT INTO llm_usage (kind, model, estimated_cost_usd) VALUES ('ask', 'm', 5.0)"
    )
    conn.commit()
    model = FakeSummaryModel()

    report = summarize_version(
        conn, tmp_path, model, version, model_name="m", budget_usd=1.0, embedder=fake_embedder
    )

    assert report.stopped_by_budget
    assert report.summarized == 0
    assert model.calls == []


def test_limit_caps_the_number_of_files(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    report = summarize_version(
        conn, tmp_path, FakeSummaryModel(), version, model_name="m", limit=2, embedder=fake_embedder
    )
    assert report.summarized == 2


def test_embed_pending_only_fills_missing_vectors(conn, seed_version, tmp_path, fake_embedder):
    _, version = seed_three(conn, seed_version)
    summarize_version(conn, tmp_path, FakeSummaryModel(), version, model_name="m", embedder=None)
    assert conn.execute("SELECT count(*) FROM class_summaries WHERE embedding IS NULL").fetchone()[0] == 3
    assert embed_pending(conn, fake_embedder, version.version_id) == 3
    assert embed_pending(conn, fake_embedder, version.version_id) == 0


def test_estimate_reports_files_and_cost_without_calling_a_model(conn, seed_version, tmp_path):
    _, version = seed_three(conn, seed_version)
    est = estimate(conn, tmp_path, version, model_name="gemini-3.5-flash-lite")
    assert est.files == 3
    assert est.input_tokens > 0
    assert est.cost_usd > 0
```

- [x] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_summarize.py -q`
Expected: FAIL (`ImportError: cannot import name 'embed_pending'`).

- [x] **Step 3: Implement** (append to `src/app_intel/summarize.py`; add these imports at the top: `from concurrent.futures import ThreadPoolExecutor`, `from app_intel import db`, `from app_intel.ask import AskError, AskModel, estimate_cost`, `from app_intel.budget import BudgetExceededError, check_budget, record_usage`, `from app_intel.embeddings import Embedder, vector_literal`)

```python
EMBED_BATCH = 64
OUTPUT_TOKENS_PER_FILE = 90
CHARS_PER_TOKEN = 3.5


@dataclass
class SummarizeReport:
    files_selected: int = 0
    summarized: int = 0
    failed: int = 0
    embedded: int = 0
    stopped_by_budget: bool = False
    error: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True)
class Estimate:
    files: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    stats: SelectionStats


def estimate(
    conn: psycopg.Connection, sources_root: Path, version: db.AnalyzedVersion, *, model_name: str
) -> Estimate:
    jobs, stats = select_files(conn, Path(sources_root) / version.source_dir, version.version_id)
    chars = sum(len(j.text) for j in jobs) + 400 * len(pack(jobs))
    in_tokens = int(chars / CHARS_PER_TOKEN)
    out_tokens = OUTPUT_TOKENS_PER_FILE * len(jobs)
    return Estimate(len(jobs), in_tokens, out_tokens, estimate_cost(model_name, in_tokens, out_tokens), stats)


def _call(model: AskModel, model_name: str, batch: list[FileJob]) -> tuple[dict[str, tuple[str, str]], int, int]:
    session = model.start_session(model_name, SYSTEM_PROMPT, [])
    turn = model.send(session, user_message=build_prompt(batch))
    return parse_reply(turn.text or "", {j.file for j in batch}), turn.input_tokens, turn.output_tokens


def _run_batch(
    model: AskModel, model_name: str, batch: list[FileJob]
) -> tuple[dict[str, tuple[str, str]], int, int]:
    """Summarize a batch; files the model skipped are retried one at a time."""
    results, in_tok, out_tok = _call(model, model_name, batch)
    if len(batch) > 1:
        for item in batch:
            if item.file not in results:
                single, i, o = _call(model, model_name, [item])
                results.update(single)
                in_tok += i
                out_tok += o
    return results, in_tok, out_tok


def summarize_version(
    conn: psycopg.Connection,
    sources_root: Path,
    model: AskModel,
    version: db.AnalyzedVersion,
    *,
    model_name: str,
    budget_usd: float | None = None,
    limit: int | None = None,
    workers: int = 6,
    embedder: Embedder | None = None,
) -> SummarizeReport:
    """Summarize the version's meaningful files, store the rows, then embed them."""
    report = SummarizeReport()
    jobs, _ = select_files(conn, Path(sources_root) / version.source_dir, version.version_id)
    if limit is not None:
        jobs = jobs[:limit]
    report.files_selected = len(jobs)
    by_file = {j.file: j for j in jobs}
    batches = pack(jobs)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(batches), workers):
            wave = batches[start : start + workers]
            try:
                check_budget(conn, budget_usd)
            except BudgetExceededError as exc:
                report.stopped_by_budget = True
                report.error = str(exc)
                break
            futures = [pool.submit(_run_batch, model, model_name, b) for b in wave]
            wave_failed = 0
            for batch, future in zip(wave, futures):
                try:
                    results, in_tok, out_tok = future.result()
                except AskError as exc:
                    report.failed += len(batch)
                    report.error = str(exc)
                    wave_failed += 1
                    continue
                cost = estimate_cost(model_name, in_tok, out_tok)
                record_usage(
                    conn,
                    kind="summarize",
                    model=model_name,
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    estimated_cost_usd=cost,
                    package=version.package,
                )
                report.input_tokens += in_tok
                report.output_tokens += out_tok
                report.cost_usd += cost
                for item in batch:
                    got = results.get(item.file)
                    if got is None:
                        report.failed += 1
                        continue
                    conn.execute(
                        """
                        INSERT INTO class_summaries
                            (version_id, file, class_name, suggested_name, summary, model)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (version_id, file) DO NOTHING
                        """,
                        (version.version_id, item.file, by_file[item.file].class_name, got[0], got[1], model_name),
                    )
                    report.summarized += 1
                conn.commit()
            if wave_failed == len(wave):
                break  # every request in the wave failed: stop instead of burning retries

    if embedder is not None:
        report.embedded = embed_pending(conn, embedder, version.version_id)
    return report


def embed_pending(conn: psycopg.Connection, embedder: Embedder, version_id: int) -> int:
    """Embed every summary of `version_id` that has no vector yet. Returns how many."""
    rows = conn.execute(
        """
        SELECT file, class_name, suggested_name, summary
        FROM class_summaries WHERE version_id = %s AND embedding IS NULL ORDER BY file
        """,
        (version_id,),
    ).fetchall()
    done = 0
    for start in range(0, len(rows), EMBED_BATCH):
        chunk = rows[start : start + EMBED_BATCH]
        texts = [f"{name} ({cls}): {summary}" for _, cls, name, summary in chunk]
        for (file, *_), vec in zip(chunk, embedder.embed(texts)):
            conn.execute(
                "UPDATE class_summaries SET embedding = %s::vector WHERE version_id = %s AND file = %s",
                (vector_literal(vec), version_id, file),
            )
        conn.commit()
        done += len(chunk)
    return done
```

- [x] **Step 4: Run tests**

Run: `uv run pytest tests/test_summarize.py -q`
Expected: 17 passed.

- [x] **Step 5: Commit**

```bash
git add src/app_intel/summarize.py tests/test_summarize.py
git commit -m "Summarize files in parallel batches, store and embed the results"
```

---

### Task 5: Semantic search query and the Ask tool

**Files:**
- Create: `src/app_intel/semantic.py`, `tests/test_semantic.py`
- Modify: `src/app_intel/ask.py`, `tests/test_ask.py`

- [x] **Step 1: Write the failing tests** (`tests/test_semantic.py`)

```python
from app_intel import db
from app_intel.embeddings import vector_literal
from app_intel.semantic import count_summaries, semantic_search


def seed_summaries(conn, version_id, fake_embedder, rows):
    for file, cls, name, summary in rows:
        vec = fake_embedder.embed([f"{name} ({cls}): {summary}"])[0]
        conn.execute(
            """INSERT INTO class_summaries
               (version_id, file, class_name, suggested_name, summary, model, embedding)
               VALUES (%s, %s, %s, %s, %s, 'm', %s::vector)""",
            (version_id, file, cls, name, summary, vector_literal(vec)),
        )
    conn.commit()


def test_semantic_search_ranks_by_meaning_and_scopes_to_the_version(conn, seed_version, fake_embedder):
    seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    other = seed_version(package="com.example.other", sha="ffff111122223333")
    other_version = db.resolve_version(conn, "com.example.other")
    seed_summaries(
        conn,
        version.version_id,
        fake_embedder,
        [
            ("a/b/c.java", "a.b.c", "TotpCodeGenerator", "Generates one time password codes from a secret."),
            ("a/b/d.java", "a.b.d", "SettingsScreen", "Renders the settings screen."),
        ],
    )
    seed_summaries(
        conn,
        other_version.version_id,
        fake_embedder,
        [("x/y.java", "x.y", "TotpCodeGenerator", "Generates one time password codes.")],
    )

    hits = semantic_search(conn, fake_embedder, version.version_id, "one time password code", limit=5)

    assert [h.file for h in hits] == ["a/b/c.java", "a/b/d.java"]
    assert hits[0].suggested_name == "TotpCodeGenerator"
    assert hits[0].similarity > hits[1].similarity


def test_count_summaries(conn, seed_version, fake_embedder):
    seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    assert count_summaries(conn, version.version_id) == 0
    seed_summaries(conn, version.version_id, fake_embedder, [("a.java", "a", "A", "does a")])
    assert count_summaries(conn, version.version_id) == 1
```

- [x] **Step 2: Run to verify it fails**

Run: `uv run pytest tests/test_semantic.py -q`
Expected: FAIL (`ModuleNotFoundError: app_intel.semantic`).

- [x] **Step 3: Implement** (`src/app_intel/semantic.py`)

```python
"""Query the embedded class summaries by meaning."""

from dataclasses import dataclass

import psycopg

from app_intel.embeddings import Embedder, vector_literal


@dataclass(frozen=True)
class SemanticHit:
    file: str
    class_name: str
    suggested_name: str
    summary: str
    similarity: float


def count_summaries(conn: psycopg.Connection, version_id: int) -> int:
    row = conn.execute(
        "SELECT count(*) FROM class_summaries WHERE version_id = %s AND embedding IS NOT NULL",
        (version_id,),
    ).fetchone()
    return int(row[0])


def semantic_search(
    conn: psycopg.Connection, embedder: Embedder, version_id: int, query: str, limit: int = 8
) -> list[SemanticHit]:
    """Return the summaries closest in meaning to `query`, best first."""
    vec = vector_literal(embedder.embed([query])[0])
    rows = conn.execute(
        """
        SELECT file, class_name, suggested_name, summary, 1 - (embedding <=> %s::vector) AS sim
        FROM class_summaries
        WHERE version_id = %s AND embedding IS NOT NULL
        ORDER BY embedding <=> %s::vector
        LIMIT %s
        """,
        (vec, version_id, vec, limit),
    ).fetchall()
    return [SemanticHit(f, c, n, s, float(sim)) for f, c, n, s, sim in rows]
```

- [x] **Step 4: Run tests**

Run: `uv run pytest tests/test_semantic.py -q`
Expected: 2 passed.

- [x] **Step 5: Write the failing Ask tests** (append to `tests/test_ask.py`; check the file's imports first and add `AppToolbox`, `db`, `RipgrepSearcher` imports only if missing)

```python
def test_semantic_search_tool_returns_hits(conn, seed_version, tmp_path, fake_embedder):
    from app_intel import db
    from app_intel.ask import AppToolbox
    from app_intel.embeddings import vector_literal
    from app_intel.search import RipgrepSearcher

    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    vec = fake_embedder.embed(["TotpCodeGenerator (a.b.c): makes one time password codes"])[0]
    conn.execute(
        """INSERT INTO class_summaries (version_id, file, class_name, suggested_name, summary, model, embedding)
           VALUES (%s, 'a/b/c.java', 'a.b.c', 'TotpCodeGenerator', 'makes one time password codes', 'm', %s::vector)""",
        (version.version_id, vector_literal(vec)),
    )
    conn.commit()
    toolbox = AppToolbox(conn, version, app_dir, RipgrepSearcher(), embedder=fake_embedder)

    result, summary = toolbox.dispatch("semantic_search", {"query": "one time password"})

    assert result["results"][0]["file"] == "a/b/c.java"
    assert result["results"][0]["suggested_name"] == "TotpCodeGenerator"
    assert summary == "1 results"


def test_semantic_search_tool_explains_when_there_are_no_summaries(conn, seed_version, fake_embedder):
    from app_intel import db
    from app_intel.ask import AppToolbox
    from app_intel.search import RipgrepSearcher

    app_dir = seed_version()
    version = db.resolve_version(conn, "com.example.demo")
    toolbox = AppToolbox(conn, version, app_dir, RipgrepSearcher(), embedder=fake_embedder)

    result, _ = toolbox.dispatch("semantic_search", {"query": "anything"})

    assert result["results"] == []
    assert "app-intel summarize" in result["note"]
```

- [x] **Step 6: Run to verify they fail**

Run: `uv run pytest tests/test_ask.py -q -k semantic`
Expected: FAIL (`unexpected keyword argument 'embedder'`).

- [x] **Step 7: Implement the Ask changes** in `src/app_intel/ask.py`

a. Imports: add `from app_intel.embeddings import Embedder, default_embedder` and `from app_intel.semantic import count_summaries, semantic_search`.

b. Add this entry to `TOOL_SCHEMAS` (before `find_classes`):

```python
    {
        "name": "semantic_search",
        "description": "Find source files by what they DO, using LLM summaries of the code. Best for obfuscated apps where class names are meaningless. Returns file, class name, a suggested readable name and a summary. Always `read_file` a hit before citing it.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "What the code does, in plain English"},
                "limit": {"type": "INTEGER", "description": "Max results to return (default 8)"},
            },
            "required": ["query"],
        },
    },
```

c. `AppToolbox.__init__`: add parameter `embedder: Embedder | None = None` and store `self.embedder = embedder`.

d. In `dispatch`, add `"semantic_search": self._semantic_search,` to `handlers`. In `_summarize`, add before `return "ok"`:

```python
        if name == "semantic_search":
            return f"{len(result.get('results', []))} results"
```

e. Add the handler method to `AppToolbox`:

```python
    def _semantic_search(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        if not query:
            return {"error": "query is required"}
        if count_summaries(self.conn, self.version.version_id) == 0:
            return {
                "results": [],
                "note": f"No summaries for this app yet. Run: app-intel summarize {self.version.package}. "
                "Use search_code or find_classes instead.",
            }
        embedder = self.embedder or default_embedder()
        limit = max(1, min(int(args.get("limit", 8)), 25))
        hits = semantic_search(self.conn, embedder, self.version.version_id, query, limit)
        return {
            "results": [
                {
                    "file": h.file,
                    "class_name": h.class_name,
                    "suggested_name": h.suggested_name,
                    "summary": h.summary,
                    "similarity": round(h.similarity, 3),
                }
                for h in hits
            ]
        }
```

f. `ask_app`: add keyword parameter `embedder: Embedder | None = None` and construct `AppToolbox(conn, version, app_dir, searcher, embedder=embedder)`.

g. System prompt line 36 (`3. Use ...`): append the sentence ` When class names look obfuscated, try `semantic_search` first to find files by what they do, then `read_file` them.` inside the same sentence list.

h. `GeminiAskModel.start_session`: replace `tools=[types.Tool(function_declarations=declarations)],` with `tools=[types.Tool(function_declarations=declarations)] if declarations else None,` (summarization sends no tools).

- [x] **Step 8: Run the full suite**

Run: `uv run pytest -q`
Expected: all pass.

- [x] **Step 9: Commit**

```bash
git add src/app_intel/semantic.py src/app_intel/ask.py tests/test_semantic.py tests/test_ask.py
git commit -m "Add the semantic_search tool to Ask"
```

---

### Task 6: CLI command and docs

**Files:**
- Modify: `src/app_intel/cli.py`, `README.md`

- [x] **Step 1: Add the handler** to `src/app_intel/cli.py` (after `_eval`; add imports `from app_intel import summarize as summarize_mod` and `from app_intel.embeddings import default_embedder` at the top, matching the file's import style)

```python
def _summarize(conn: psycopg.Connection, settings: Settings, args: argparse.Namespace) -> int:
    model_name = args.model or settings.ask_model
    try:
        version = db.resolve_version(conn, args.package, version_name=args.version)
    except db.VersionNotFoundError as exc:
        print(exc)
        return 1

    est = summarize_mod.estimate(conn, settings.sources_dir, version, model_name=model_name)
    s = est.stats
    print(
        f"{version.package} {version.version_name}: {est.files} files to summarize "
        f"(skipped: {s.generated} generated, {s.too_small} too small, {s.already_done} already done, "
        f"{s.missing} missing)"
    )
    print(
        f"estimate with {model_name}: ~{est.input_tokens:,} in / ~{est.output_tokens:,} out tokens, "
        f"~${est.cost_usd:.2f}"
    )
    if args.estimate:
        return 0

    try:
        searcher, model = build_ask_dependencies(settings)
    except MissingApiKeyError as exc:
        print(exc)
        return 2
    budget = settings.budget_usd if args.budget is None else args.budget
    try:
        embedder = default_embedder()
    except RuntimeError as exc:
        print(exc)
        return 1

    report = summarize_mod.summarize_version(
        conn,
        settings.sources_dir,
        model,
        version,
        model_name=model_name,
        budget_usd=budget,
        limit=args.limit,
        embedder=embedder,
    )
    print(
        f"summarized {report.summarized} | failed {report.failed} | embedded {report.embedded} | "
        f"{report.input_tokens:,} in / {report.output_tokens:,} out | ${report.cost_usd:.4f}"
    )
    if report.error:
        print(report.error)
    return 1 if report.stopped_by_budget or report.error else 0
```

(If `db` is not imported in `cli.py`, add `from app_intel import db`.)

- [x] **Step 2: Register the subcommand** (next to the `eval` parser in `build_parser`)

```python
    p = subcommands.add_parser(
        "summarize", help="Summarize an app's meaningful source files with an LLM and embed them for semantic_search"
    )
    p.add_argument("package")
    p.add_argument("--version", help="Version name (default: newest analyzed)")
    p.add_argument("--estimate", action="store_true", help="Only print the file count and projected cost")
    p.add_argument("--limit", type=int, help="Summarize at most N files")
    p.add_argument("--model", help="Override the summarizing model")
    p.add_argument("--budget", type=float, help="Override hard cumulative LLM spend cap in USD")
    p.set_defaults(handler=_summarize)
```

- [x] **Step 3: Smoke-test the estimate**

Run: `uv run app-intel summarize com.google.android.apps.authenticator2 --estimate`
Expected: prints a file count and a cost line, calls no model, exits 0.

- [x] **Step 4: Update `README.md`**: in the stage table change the last row to `| Deep index — summaries & embeddings | Working (`app-intel summarize <package>`) |`; add a line under the command list: `uv run app-intel summarize <package> [--estimate] [--limit N]   # LLM-summarize files and embed them; enables semantic_search`; update the Status line to say embeddings and summaries are working for a single app at a time.

- [x] **Step 5: Run the full suite**

Run: `uv run pytest -q`
Expected: all pass.

- [x] **Step 6: Commit**

```bash
git add src/app_intel/cli.py README.md
git commit -m "Add the summarize command and document it"
```

---

### Task 7: Real run and eval

- [x] **Step 1: Estimate Authenticator.** `uv run app-intel summarize com.google.android.apps.authenticator2 --estimate`. If the estimate exceeds $2.50, stop and report to the user before spending anything.
- [x] **Step 2: Run it** with a cumulative cap: `uv run app-intel summarize com.google.android.apps.authenticator2 --budget 3.5`. The first run downloads the embedding model (about 130 MB). Expected: a report with `summarized` near the estimate and a small `failed`.
- [x] **Step 3: Spot-check ten summaries** against the real code in SQL: `SELECT file, suggested_name, summary FROM class_summaries ORDER BY random() LIMIT 10`.
- [x] **Step 4: Rerun the eval** for `com.google.android.apps.authenticator2` with `--no-escalate` and compare with the earlier result (`auth-01` failed with correct citations but the wrong file).
- [x] **Step 5: Push and update the PR** (`gh auth switch -u mohamedkhairy953` first), then report results and the cost to the user.
