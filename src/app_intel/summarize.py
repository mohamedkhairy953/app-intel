"""Summarize an app's meaningful source files with an LLM, then embed the summaries."""

import json
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import psycopg

from app_intel import db
from app_intel.ask import AskError, AskModel, estimate_cost
from app_intel.budget import BudgetExceededError, check_budget, record_usage
from app_intel.embeddings import Embedder, vector_literal

MIN_CHARS = 500
MIN_LINES = 15
MAX_SEND_CHARS = 6000
HEAD_CHARS = 4500
PACK_CHARS = 12000
EMBED_BATCH = 64
OUTPUT_TOKENS_PER_FILE = 90
CHARS_PER_TOKEN = 2.3  # measured: Java source tokenizes at roughly 2-2.5 chars per token
# Seconds to wait before each retry of a rate-limited request; after the last one the call fails.
RATE_LIMIT_WAITS = (30.0, 60.0, 120.0, 240.0, 480.0)

_GENERATED_SUFFIXES = ("Binding", "Directions", "Args")
_SIGNATURE_RE = re.compile(
    r"^\s*(?:public|protected|private|static|final|abstract|synchronized)[^;=]*\)\s*(?:throws [\w., ]+)?\{?\s*$",
    re.MULTILINE,
)
_TRUNCATION_MARK = "\n// ... truncated; remaining method signatures:\n"

SYSTEM_PROMPT = (
    "You are an Android reverse-engineering assistant. You read decompiled Java files whose "
    "names may be obfuscated and describe what each one does, so engineers can search the "
    "code by meaning."
)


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
    conn: psycopg.Connection, app_dir: Path, version_id: int, prefix: str | None = None
) -> tuple[list[FileJob], SelectionStats]:
    """Return the files worth summarizing for one version, skipping ones already summarized.

    `prefix` limits the run to files whose path starts with it (for example an app's own package).
    """
    stats = SelectionStats()
    rows = conn.execute(
        """
        SELECT DISTINCT ON (c.file) c.file, c.name,
               EXISTS (SELECT 1 FROM class_summaries s
                       WHERE s.version_id = c.version_id AND s.file = c.file)
        FROM classes c
        WHERE c.version_id = %s AND (%s::text IS NULL OR c.file LIKE %s)
        ORDER BY c.file, length(c.name), c.name
        """,
        (version_id, prefix, (prefix or "").replace("\\", "/").replace("%", "").replace("_", "\\_") + "%"),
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


def estimate(
    conn: psycopg.Connection,
    sources_root: Path,
    version: db.AnalyzedVersion,
    *,
    model_name: str,
    prefix: str | None = None,
) -> Estimate:
    jobs, stats = select_files(conn, Path(sources_root) / version.source_dir, version.version_id, prefix)
    chars = sum(len(j.text) for j in jobs) + 400 * len(pack(jobs))
    in_tokens = int(chars / CHARS_PER_TOKEN)
    out_tokens = OUTPUT_TOKENS_PER_FILE * len(jobs)
    return Estimate(len(jobs), in_tokens, out_tokens, estimate_cost(model_name, in_tokens, out_tokens), stats)


def is_rate_limited(exc: Exception) -> bool:
    text = str(exc)
    return "429" in text or "RESOURCE_EXHAUSTED" in text or "rate limit" in text.lower()


def _call(
    model: AskModel, model_name: str, batch: list[FileJob], sleep: Callable[[float], None] = time.sleep
) -> tuple[dict[str, tuple[str, str]], int, int]:
    """Send one batch. A rate-limited request waits and retries, with longer waits each time."""
    prompt = build_prompt(batch)
    for wait in (*RATE_LIMIT_WAITS, None):
        try:
            session = model.start_session(model_name, SYSTEM_PROMPT, [])
            turn = model.send(session, user_message=prompt)
            break
        except AskError as exc:
            if wait is None or not is_rate_limited(exc):
                raise
            sleep(wait)
    return parse_reply(turn.text or "", {j.file for j in batch}), turn.input_tokens, turn.output_tokens


def _run_batch(
    model: AskModel, model_name: str, batch: list[FileJob], sleep: Callable[[float], None] = time.sleep
) -> tuple[dict[str, tuple[str, str]], int, int]:
    """Summarize a batch; files the model skipped are retried one at a time."""
    results, in_tok, out_tok = _call(model, model_name, batch, sleep)
    if len(batch) > 1:
        for item in batch:
            if item.file not in results:
                single, i, o = _call(model, model_name, [item], sleep)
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
    prefix: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SummarizeReport:
    """Summarize the version's meaningful files, store the rows, then embed them."""
    report = SummarizeReport()
    jobs, _ = select_files(conn, Path(sources_root) / version.source_dir, version.version_id, prefix)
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
            futures = [pool.submit(_run_batch, model, model_name, b, sleep) for b in wave]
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
