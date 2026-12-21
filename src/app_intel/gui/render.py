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
