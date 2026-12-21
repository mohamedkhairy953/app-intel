"""Extract and verify `file:line` citations against an app's decompiled source directory."""

import re
from dataclasses import dataclass
from pathlib import Path

# Matches relative paths like `org/example/Foo.java:42`, `defpackage/a.java:10-20`,
# or `AndroidManifest.xml:15` (with optional surrounding backticks or parentheses).
_CITATION_RE = re.compile(
    r"(?<![A-Za-z0-9_./\\-])"
    r"([A-Za-z0-9_$.\-]+(?:/[A-Za-z0-9_$.\-]+)*\.(?:java|kt|xml))"
    r":(\d+)(?:-(\d+))?"
)


@dataclass(frozen=True)
class Citation:
    file: str
    line: int
    end_line: int | None
    valid: bool
    reason: str | None = None
    snippet: str | None = None

    @property
    def label(self) -> str:
        if self.end_line is not None:
            return f"{self.file}:{self.line}-{self.end_line}"
        return f"{self.file}:{self.line}"


@dataclass(frozen=True)
class CitationReport:
    verified: list[Citation]
    invalid: list[Citation]

    @property
    def total(self) -> int:
        return len(self.verified) + len(self.invalid)

    @property
    def all_valid(self) -> bool:
        return len(self.verified) > 0 and len(self.invalid) == 0


def extract_citations(text: str) -> list[tuple[str, int, int | None]]:
    """Return unique `(file, line, end_line)` tuples in order of first appearance."""
    seen: set[tuple[str, int, int | None]] = set()
    found: list[tuple[str, int, int | None]] = []
    for match in _CITATION_RE.finditer(text):
        rel = match.group(1).lstrip("./")
        start = int(match.group(2))
        end = int(match.group(3)) if match.group(3) else None
        key = (rel, start, end)
        if key not in seen:
            seen.add(key)
            found.append(key)
    return found


def _safe_resolve(app_dir: Path, rel_file: str) -> Path | None:
    root = app_dir.resolve()
    candidate = (root / rel_file).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def verify_citations(app_dir: Path, text: str) -> CitationReport:
    """Open every `file:line` cited in `text` and confirm it exists inside `app_dir`."""
    app_dir = Path(app_dir)
    verified: list[Citation] = []
    invalid: list[Citation] = []
    line_cache: dict[Path, list[str]] = {}

    for rel, start, end in extract_citations(text):
        path = _safe_resolve(app_dir, rel)
        if path is None or not path.is_file():
            invalid.append(
                Citation(file=rel, line=start, end_line=end, valid=False, reason="file not found")
            )
            continue

        lines = line_cache.get(path)
        if lines is None:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            line_cache[path] = lines

        line_count = len(lines)
        if start < 1 or start > line_count:
            invalid.append(
                Citation(
                    file=rel,
                    line=start,
                    end_line=end,
                    valid=False,
                    reason=f"line {start} out of range (1..{line_count})",
                )
            )
            continue
        if end is not None and (end < start or end > line_count):
            invalid.append(
                Citation(
                    file=rel,
                    line=start,
                    end_line=end,
                    valid=False,
                    reason=f"range {start}-{end} out of range (1..{line_count})",
                )
            )
            continue

        snippet = lines[start - 1].strip()[:200]
        verified.append(
            Citation(file=rel, line=start, end_line=end, valid=True, snippet=snippet)
        )

    return CitationReport(verified=verified, invalid=invalid)
