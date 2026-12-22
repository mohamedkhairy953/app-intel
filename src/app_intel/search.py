"""Fast regex/literal code search over decompiled app sources via ripgrep."""

import base64
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import psycopg

from app_intel import db

MAX_LINE_LENGTH = 500


class SearchError(Exception):
    """Code search could not run or the app has no analyzed source."""


@dataclass(frozen=True)
class CodeMatch:
    file: str
    line: int
    text: str
    submatches: tuple[tuple[int, int], ...] = ()


@dataclass(frozen=True)
class SearchResult:
    package: str
    version_name: str
    source_dir: str
    matches: list[CodeMatch]
    truncated: bool = False


class CodeSearcher(Protocol):
    def search(
        self,
        source_dir: Path,
        pattern: str,
        *,
        ignore_case: bool = False,
        fixed_strings: bool = False,
        glob: str | None = None,
        limit: int = 100,
    ) -> tuple[list[CodeMatch], bool]:
        """Search `source_dir` for `pattern` and return `(matches, truncated)`."""


class RipgrepSearcher:
    """Runs ripgrep (`rg --json`) and streams matches up to a global limit."""

    def __init__(self, exe: str | Path = "rg", max_line_length: int = MAX_LINE_LENGTH):
        self.exe = exe
        self.max_line_length = max_line_length

    def search(
        self,
        source_dir: Path,
        pattern: str,
        *,
        ignore_case: bool = False,
        fixed_strings: bool = False,
        glob: str | None = None,
        limit: int = 100,
    ) -> tuple[list[CodeMatch], bool]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        source_dir = Path(source_dir)
        if not source_dir.is_dir():
            raise SearchError(f"Source directory not found: {source_dir}")

        command = [
            str(self.exe),
            "--json",
            "--no-ignore",
            "--hidden",
            "--no-config",
        ]
        if ignore_case:
            command.append("--ignore-case")
        if fixed_strings:
            command.append("--fixed-strings")
        if glob:
            command.extend(["--glob", glob])
        # Always bind the query with -e so patterns starting with '-' cannot act as flags.
        command.extend(["-e", pattern, "."])

        try:
            proc = subprocess.Popen(
                command,
                cwd=source_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as exc:
            raise SearchError(f"Could not run ripgrep ({self.exe}): {exc}") from exc

        matches: list[CodeMatch] = []
        truncated = False
        assert proc.stdout is not None
        assert proc.stderr is not None
        try:
            for raw_line in proc.stdout:
                if not raw_line.strip():
                    continue
                event = json.loads(raw_line)
                if event.get("type") != "match":
                    continue
                if len(matches) >= limit:
                    truncated = True
                    break
                matches.append(self._parse_match(event["data"]))
        finally:
            if truncated:
                proc.terminate()
            proc.stdout.close()
            stderr_text = "" if truncated else proc.stderr.read()
            proc.stderr.close()
            try:
                returncode = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                returncode = proc.wait()

        if not truncated and returncode not in (0, 1):
            detail = stderr_text.strip() or f"ripgrep exited with code {returncode}"
            raise SearchError(detail)
        return matches, truncated

    def _parse_match(self, data: dict) -> CodeMatch:
        file_path = _decode_field(data["path"]).replace("\\", "/").removeprefix("./")
        line_num = int(data["line_number"])
        text = _decode_field(data["lines"]).rstrip("\r\n")
        if len(text) > self.max_line_length:
            text = text[: self.max_line_length]

        submatches = []
        for sub in data.get("submatches", ()):
            start = int(sub["start"])
            end = int(sub["end"])
            if start < len(text):
                submatches.append((start, min(end, len(text))))

        return CodeMatch(
            file=file_path,
            line=line_num,
            text=text,
            submatches=tuple(submatches),
        )


def _decode_field(field: dict) -> str:
    if "text" in field:
        return field["text"]
    return base64.b64decode(field["bytes"]).decode("utf-8", errors="replace")


def search_code(
    conn: psycopg.Connection,
    sources_root: Path,
    searcher: CodeSearcher,
    package: str,
    pattern: str,
    *,
    version_name: str | None = None,
    ignore_case: bool = False,
    fixed_strings: bool = False,
    glob: str | None = None,
    limit: int = 100,
) -> SearchResult:
    """Resolve `package` to its analyzed source folder and run a code search."""
    try:
        resolved = db.resolve_version(conn, package, version_name)
    except db.VersionNotFoundError as exc:
        raise SearchError(str(exc)) from exc

    app_dir = Path(sources_root) / resolved.source_dir
    if not app_dir.is_dir():
        raise SearchError(f"Source directory missing on disk: {app_dir}")

    matches, truncated = searcher.search(
        app_dir,
        pattern,
        ignore_case=ignore_case,
        fixed_strings=fixed_strings,
        glob=glob,
        limit=limit,
    )
    return SearchResult(
        package=resolved.package,
        version_name=resolved.version_name,
        source_dir=resolved.source_dir,
        matches=matches,
        truncated=truncated,
    )
